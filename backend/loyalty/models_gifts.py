"""
Bierhoppen deck gifts.

A special card in the member's daily swipe deck ("Een cadeautje!") that
awards loyalty points or a discount/free-product code when claimed.
MEMBER-ONLY by design — the guest swipe funnel never sees these (legal
constraint: no undisclosed chance-based rewards for anonymous visitors).

Imported at the end of models.py so `from loyalty.models import DeckGift`
works (same idiom as models_campaigns.py / models_grants.py).
"""
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.conf import settings
from django.db import models

__all__ = ['DeckGift', 'DeckGiftAward']


class DeckGift(models.Model):
    """
    Admin-defined gift that can be offered in the Bierhoppen deck.

    `mode='fixed'` offers the gift to every eligible member during the
    window; `mode='random'` rolls 1-in-`odds` per (gift, user, date) —
    deterministically, so rebuilding a deck never re-rolls a different
    answer. `total_cap` is a hard ceiling on CLAIMED awards (not offers),
    enforced at claim time.
    """
    TYPE_POINTS = 'points'
    TYPE_DISCOUNT_CODE = 'discount_code'
    TYPE_FREE_PRODUCT = 'free_product'
    GIFT_TYPE_CHOICES = [
        (TYPE_POINTS, 'Punten'),
        (TYPE_DISCOUNT_CODE, 'Kortingscode'),
        (TYPE_FREE_PRODUCT, 'Gratis product'),
    ]

    DISCOUNT_TYPE_CHOICES = [
        ('fixed_amount', 'Vast bedrag korting'),
        ('percentage', 'Percentage korting'),
        ('free_shipping', 'Gratis verzending'),
        ('free_product', 'Gratis product'),
    ]

    MODE_FIXED = 'fixed'
    MODE_RANDOM = 'random'
    MODE_CHOICES = [
        (MODE_FIXED, 'Iedereen in de periode'),
        (MODE_RANDOM, '1 op N decks'),
    ]

    name = models.CharField(
        max_length=120, help_text="Interne naam, alleen zichtbaar in de admin"
    )
    card_title = models.CharField(
        max_length=80, help_text="Titel op de kaart, bijv. 'Een cadeautje!'"
    )
    card_body = models.TextField(blank=True, help_text="Korte tekst op de kaart")

    gift_type = models.CharField(max_length=20, choices=GIFT_TYPE_CHOICES)

    # Action config: points
    points = models.PositiveIntegerField(
        default=0,
        help_text="Advies: houd de waarde onder €449 i.v.m. kansspelbelasting "
                  "bij willekeurige cadeaus",
    )

    # Action config: discount_code / free_product. Field names match
    # loyalty.services.discounts.create_discount_code's expected config
    # attributes exactly, so a DeckGift instance can be passed straight in.
    discount_type = models.CharField(
        max_length=20, choices=DISCOUNT_TYPE_CHOICES, blank=True
    )
    discount_value = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    discount_product_gid = models.CharField(
        max_length=100, blank=True,
        help_text="Voor gratis product: Shopify product GID",
    )
    discount_validity_days = models.PositiveIntegerField(default=30)
    discount_title = models.CharField(
        max_length=120, blank=True,
        help_text="Titel van de korting in Shopify; leeg = automatische titel",
    )

    mode = models.CharField(max_length=10, choices=MODE_CHOICES, default=MODE_FIXED)
    odds = models.PositiveIntegerField(
        default=50,
        validators=[MinValueValidator(1)],
        help_text="Alleen voor 'willekeurig': 1 op de N decks krijgt dit cadeau aangeboden",
    )

    window_start = models.DateField(help_text="Eerste dag (inclusief)")
    window_end = models.DateField(help_text="Laatste dag (inclusief)")
    active = models.BooleanField(default=False)

    total_cap = models.PositiveIntegerField(
        null=True, blank=True,
        help_text="Prijzenpot-plafond; houd de totale potwaarde ≤ €4.500 "
                  "voor het kleine-kansspelregime. Leeg = geen limiet.",
    )
    terms_url = models.URLField(
        blank=True,
        help_text="Spelvoorwaarden — VERPLICHT bij willekeurige cadeaus",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Bierhoppen cadeau'
        verbose_name_plural = 'Bierhoppen cadeaus'

    def __str__(self):
        state = 'actief' if self.active else 'uit'
        return f"{self.name} ({self.get_gift_type_display()}, {state})"

    def clean(self):
        super().clean()
        errors = {}

        if self.mode == self.MODE_RANDOM and not self.terms_url:
            errors['terms_url'] = (
                "Verplicht bij willekeurige cadeaus (kansspelvoorwaarden)."
            )

        if self.gift_type == self.TYPE_POINTS and not self.points:
            errors['points'] = "Vul het aantal punten in voor een puntencadeau."

        if self.gift_type == self.TYPE_FREE_PRODUCT:
            if not self.discount_product_gid:
                errors['discount_product_gid'] = (
                    "Verplicht voor een gratis-productcadeau."
                )
            # Keep the duck-typed config self-consistent for
            # create_discount_code, which reads discount_type.
            self.discount_type = self.TYPE_FREE_PRODUCT

        if self.gift_type == self.TYPE_DISCOUNT_CODE:
            if not self.discount_type:
                errors['discount_type'] = "Kies een kortingstype."
            elif self.discount_type != 'free_shipping' and self.discount_value is None:
                errors['discount_value'] = (
                    "Vul een waarde in (niet nodig bij gratis verzending)."
                )

        if errors:
            raise ValidationError(errors)

    @classmethod
    def active_for(cls, date):
        """Active gifts whose inclusive window contains `date`."""
        return cls.objects.filter(
            active=True, window_start__lte=date, window_end__gte=date
        )


class DeckGiftAward(models.Model):
    """
    One member's state for one gift: offered -> claimed/declined, or
    depleted (claim attempted after the cap was already reached — terminal,
    same as declined).
    """
    STATUS_OFFERED = 'offered'
    STATUS_CLAIMED = 'claimed'
    STATUS_DECLINED = 'declined'
    STATUS_DEPLETED = 'depleted'
    STATUS_CHOICES = [
        (STATUS_OFFERED, 'Aangeboden'),
        (STATUS_CLAIMED, 'Geclaimd'),
        (STATUS_DECLINED, 'Afgewezen'),
        (STATUS_DEPLETED, 'Pot leeg'),
    ]

    gift = models.ForeignKey(DeckGift, on_delete=models.CASCADE, related_name='awards')
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='deck_gift_awards'
    )
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_OFFERED)

    offered_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    deck_date = models.DateField(help_text="Most recent deck day this was offered on")

    # Points result
    points_awarded = models.PositiveIntegerField(null=True, blank=True)
    transaction = models.ForeignKey(
        'loyalty.PointsTransaction', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='deck_gift_awards',
    )

    # Code result
    discount_code = models.CharField(max_length=40, blank=True)
    shopify_discount_id = models.CharField(max_length=100, blank=True)
    cart_url = models.URLField(max_length=500, blank=True)
    code_expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = ['gift', 'user']
        verbose_name = 'Bierhoppen cadeau-toekenning'
        verbose_name_plural = 'Bierhoppen cadeau-toekenningen'

    def __str__(self):
        return f"{self.user.email} @ {self.gift.name}: {self.status}"
