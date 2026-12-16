"""
Bierhoppen — daily beer swipe deck.

Models for the Tinder-style swipe feature: the admin-editable settings
singleton, one verdict row per (user, product), the persisted daily deck and
the nightly-distilled taste profile.

Star-imported at the end of `recommendations/models.py` (same idiom as
`loyalty/models.py` with `models_campaigns`), so
`from recommendations.models import BeerSwipe` works.
"""

from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models


class SwipeSettings(models.Model):
    """
    Single admin-editable configuration row for Bierhoppen.

    Lets Milo tune deck size and cooldowns (and kill the feature) without a
    deploy. Always stored at pk=1 — use SwipeSettings.load().
    """

    deck_size = models.PositiveSmallIntegerField(
        default=15,
        validators=[MinValueValidator(1)],
        help_text="How many cards a member gets per day",
    )
    dislike_cooldown_days = models.PositiveIntegerField(
        default=180,
        help_text="A disliked beer may return to the deck after this many days",
    )
    skip_cooldown_days = models.PositiveIntegerField(
        default=14,
        help_text="A skipped beer may return to the deck after this many days",
    )
    enabled = models.BooleanField(
        default=True,
        help_text="Kill switch: off hides every Bierhoppen entry point in the app",
    )
    excluded_product_types = models.TextField(
        blank=True,
        # Live catalog check (2026-12-14): every one of the store's Fee
        # lines (non-beer checkout surcharges) carries product_type 'Fee'
        # or 'FeeFlex Fee'. Excluded by default so a fresh install doesn't
        # need admin tuning before the deck is safe to ship; comparison is
        # case-insensitive (see _csv_set), so this also covers 'Fee'.
        default='fee,feeflex fee',
        help_text="Comma-separated Shopify product types to keep out of the deck",
    )
    excluded_tags = models.TextField(
        blank=True,
        default='app-only,app-archived,presale',
        help_text="Comma-separated Shopify tags to keep out of the deck",
    )
    excluded_styles = models.TextField(
        blank=True,
        # Live finding 2026-12-15: glasses carry soort_bier 'Glazen', which
        # makes them a legitimate-looking STYLE — and the cold-start deck
        # picks the best product of every style, so nearly every brand-new
        # member/guest got dealt a glass. Style-level exclusion, admin-
        # tunable like the type/tag lists; comparison is case-insensitive.
        default='glazen',
        help_text="Comma-separated styles (soort_bier) to keep out of the deck",
    )
    coldstart_max_price = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        default=Decimal('15.00'),
        help_text="Price ceiling for members without enough like-history",
    )
    price_stretch_slots = models.PositiveSmallIntegerField(
        default=1,
        help_text="Cards per deck allowed ABOVE a member's price comfort (0 = never)",
    )
    guest_enabled = models.BooleanField(
        default=True,
        help_text="Kill switch for the PUBLIC (anonymous) Bierhoppen funnel, "
                  "independent from 'enabled' above (which gates the member feature)",
    )
    guest_deck_size = models.PositiveSmallIntegerField(
        default=20,
        validators=[MinValueValidator(1)],
        help_text="How many cards an anonymous guest's one-time deck has",
    )

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'recommendations_swipe_settings'
        verbose_name = 'Bierhoppen instellingen'
        verbose_name_plural = 'Bierhoppen instellingen'

    def __str__(self):
        state = 'aan' if self.enabled else 'uit'
        return f"Bierhoppen ({state}): {self.deck_size} kaarten per dag"

    def save(self, *args, **kwargs):
        # Singleton: there is only ever one settings row. force_insert is
        # dropped so even objects.create() upserts pk=1 instead of failing.
        self.pk = 1
        kwargs.pop('force_insert', None)
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        # Never delete the singleton — switch `enabled` off instead.
        pass

    @classmethod
    def load(cls):
        """Get the settings row, creating it with defaults if absent."""
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class BeerSwipe(models.Model):
    """
    One row per (user, product) — the latest verdict wins.

    Re-swiping after a cooldown updates this row rather than appending
    history (`times_swiped` counts how many decks the card appeared in);
    the analytics event stream keeps the raw history.

    The snapshot fields mirror `Favorite` so the liked list renders with zero
    Shopify calls and stays meaningful if a product is ever deleted.
    """

    VERDICT_LIKE = 'like'
    VERDICT_DISLIKE = 'dislike'
    VERDICT_SKIP = 'skip'
    VERDICT_CHOICES = [
        (VERDICT_LIKE, 'Like'),
        (VERDICT_DISLIKE, 'Dislike'),
        (VERDICT_SKIP, 'Skip'),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='beer_swipes',
    )
    product_id = models.CharField(max_length=50)  # Shopify product id, as string
    verdict = models.CharField(max_length=10, choices=VERDICT_CHOICES)

    # Snapshot of the card as served (mirrors Favorite)
    variant_id = models.CharField(max_length=50, blank=True)
    title = models.CharField(max_length=255, blank=True)
    vendor = models.CharField(max_length=255, blank=True)
    price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    image_url = models.URLField(max_length=500, blank=True)
    product_url = models.URLField(max_length=500, blank=True)
    untappd_rating = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    abv = models.DecimalField(max_digits=4, decimal_places=1, null=True, blank=True)
    style = models.CharField(max_length=100, blank=True)

    deck_date = models.DateField(help_text="The deck day this verdict was given")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    times_swiped = models.PositiveSmallIntegerField(default=1)
    boosted = models.BooleanField(
        default=False,
        help_text="Of de LAATSTE keer dat deze kaart werd geserveerd een "
                  "actieve DeckBoost was (zie DeckBoost) — gezet bij elk "
                  "aanmaken/bijwerken van deze rij, zodat de export de "
                  "exposure-bias kan corrigeren",
    )

    class Meta:
        db_table = 'recommendations_beer_swipe'
        unique_together = ['user', 'product_id']
        ordering = ['-updated_at']
        indexes = [
            models.Index(fields=['user', 'verdict']),
            models.Index(fields=['user', 'updated_at']),
        ]
        verbose_name = 'Bierhoppen swipe'
        verbose_name_plural = 'Bierhoppen swipes'

    def __str__(self):
        return f"{self.user.email} - {self.title or self.product_id} ({self.verdict})"


class SwipeDeck(models.Model):
    """
    The persisted deck for one (user, date).

    Generated server-side on the first GET of the day and never regenerated,
    so a refresh or reopen can't reshuffle the stack. Only ids + position are
    stored; card data is hydrated from the rich product cache at GET time.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='swipe_decks',
    )
    date = models.DateField()
    items = models.JSONField(default=list)  # [{"product_id": "123", "position": 0}, ...]
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    # Bierhoppen gift card (MEMBER-ONLY — offered at most once per gift per
    # member, decided when the deck row is first created; see
    # loyalty.services.gifts.offer_gift_for_deck and
    # services_swipe.get_or_create_deck). related_name='+' because loyalty
    # already owns the reverse accessor via DeckGiftAward itself.
    gift_award = models.ForeignKey(
        'loyalty.DeckGiftAward', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='+',
    )
    gift_position = models.PositiveSmallIntegerField(null=True, blank=True)

    class Meta:
        db_table = 'recommendations_swipe_deck'
        unique_together = ['user', 'date']
        ordering = ['-date']
        verbose_name = 'Bierhoppen deck'
        verbose_name_plural = 'Bierhoppen decks'

    def __str__(self):
        return f"{self.user.email} - {self.date} ({len(self.items or [])} kaarten)"

    @property
    def product_ids(self) -> list:
        """Deck product ids in deck order."""
        items = sorted(
            (self.items or []),
            key=lambda item: item.get('position', 0),
        )
        return [str(item.get('product_id')) for item in items if item.get('product_id')]


class SwipeEvent(models.Model):
    """
    Append-only log of every swipe ACTION.

    `BeerSwipe` is the latest-verdict-wins aggregate the deck and the liked
    list read; this is the immutable raw history kept so future scoring /
    profile logic can be recomputed from scratch. One row per action,
    including idempotent re-posts of the same verdict on the same day
    (dedupe happens at analysis time). Never updated, never deleted —
    except by the user CASCADE on account deletion (GDPR).
    """

    SOURCE_DECK = 'deck'
    SOURCE_UNLIKE = 'unlike'
    SOURCE_CHOICES = [
        (SOURCE_DECK, 'Deck swipe'),
        (SOURCE_UNLIKE, 'Unlike (liked list)'),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='swipe_events',
    )
    product_id = models.CharField(max_length=50)
    verdict = models.CharField(max_length=10, choices=BeerSwipe.VERDICT_CHOICES)
    deck_date = models.DateField()
    # Snapshot so events stay analyzable after a product disappears
    style = models.CharField(max_length=100, blank=True)
    vendor = models.CharField(max_length=255, blank=True)
    abv = models.DecimalField(max_digits=4, decimal_places=1, null=True, blank=True)
    # Price-at-swipe-time and the Untappd rating shown on the card — future
    # ML needs these and they cannot be backfilled once the catalogue moves
    # on, so they're captured here even though BeerSwipe already snapshots
    # the LATEST price (this is the price at the moment of THIS action).
    price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    untappd_rating = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    source = models.CharField(max_length=20, choices=SOURCE_CHOICES, default=SOURCE_DECK)
    boosted = models.BooleanField(
        default=False,
        help_text="Of de kaart die bij deze actie hoorde een actieve "
                  "DeckBoost-plek was. Onveranderlijk — een vastlegging van "
                  "de situatie op het moment van deze actie.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'recommendations_swipe_event'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['user', 'created_at']),
            models.Index(fields=['product_id']),
        ]
        verbose_name = 'Bierhoppen swipe-event'
        verbose_name_plural = 'Bierhoppen swipe-events'

    def __str__(self):
        return f"{self.user_id}:{self.product_id} {self.verdict} ({self.source})"


class SignalExportState(models.Model):
    """
    Single-row watermark for the nightly swipe-signal export to the Beer
    Recommender (see `tasks_signals.export_swipe_signals`).

    `last_exported_at` is only advanced AFTER every batch of a run succeeds —
    a cache key is not durable enough here (a lost watermark just means a
    harmless but noisy full re-export; the recommender's upsert is
    idempotent and replay-safe on either side). Same singleton idiom as
    `SwipeSettings.load()`.
    """

    last_exported_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'recommendations_signal_export_state'
        verbose_name = 'Bierhoppen signaal-export status'
        verbose_name_plural = 'Bierhoppen signaal-export status'

    def __str__(self):
        return f"Signal export watermark: {self.last_exported_at or 'never'}"

    def save(self, *args, **kwargs):
        # Singleton: there is only ever one state row.
        self.pk = 1
        kwargs.pop('force_insert', None)
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        # Never delete the singleton.
        pass

    @classmethod
    def load(cls):
        """Get the state row, creating it with defaults if absent."""
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class UserTasteProfile(models.Model):
    """
    Nightly distillation of a member's swipes — the reusable asset for push
    targeting and analytics. Deck ordering does NOT read this (it computes
    affinity live from the swipes, so in-deck learning is instant).
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='swipe_taste_profile',
    )
    # {style: {"likes": n, "dislikes": n, "skips": n, "affinity": 0.0-1.0}}
    style_affinity = models.JSONField(default=dict, blank=True)
    # {"mean": x, "p25": x, "p75": x} from liked beers' ABV, or {}
    abv_pref = models.JSONField(default=dict, blank=True)
    # {vendor: like_count}
    brewery_affinity = models.JSONField(default=dict, blank=True)
    # {"p50": x, "p90": x, "count": n} from liked beers' prices, or {}
    price_pref = models.JSONField(default=dict, blank=True)
    total_likes = models.IntegerField(default=0)
    total_dislikes = models.IntegerField(default=0)
    total_skips = models.IntegerField(default=0)
    computed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'recommendations_user_taste_profile'
        verbose_name = 'Bierhoppen smaakprofiel'
        verbose_name_plural = 'Bierhoppen smaakprofielen'

    def __str__(self):
        return (
            f"{self.user.email}: {self.total_likes} likes / "
            f"{self.total_dislikes} dislikes / {self.total_skips} skips"
        )


class DeckBoost(models.Model):
    """
    "Mart heeft een nieuw bier met goede marge" — an admin-defined campaign
    that pushes one product into members' and guests' swipe decks for a
    period.

    v1 is GUARANTEED-SLOT only: while a boost is active, the product gets a
    slot in each newly built deck, at a random position (deck assembly
    happens BEFORE the deterministic shuffle in `services_swipe._order_deck`
    / `_deterministic_shuffle`, so a boosted card lands wherever that
    shuffle puts it — same as any other card, no special positioning code).
    See `services_swipe._inject_boosts()` for the injection logic.

    The normal eligibility filters are NEVER bypassed: a boost whose
    product has no stock/photo, carries an excluded tag/type/style, or was
    already swiped by this member, is silently skipped for that deck —
    "geen voorraad/foto/uitgesloten stijl = geen boost". Because a swiped
    product is excluded from future decks by the existing cooldown logic,
    each member sees a boosted card at most ~once per cooldown window —
    that is intended, not a bug.
    """

    product_id = models.CharField(
        max_length=50,
        help_text="Shopify product-id van het bier dat geboost wordt",
    )
    label = models.CharField(
        max_length=200,
        blank=True,
        help_text="Interne naam voor dit boost, bijv. \"Mart's nieuwe IPA\" "
                  "— alleen zichtbaar in de admin, nooit aan de klant",
    )
    start_date = models.DateField(
        help_text="Eerste dag dat dit product een gegarandeerde plek in de deck krijgt",
    )
    end_date = models.DateField(
        help_text="Laatste dag dat dit product een gegarandeerde plek krijgt (inclusief)",
    )
    active = models.BooleanField(
        default=True,
        help_text="Uitzetten stopt de boost direct, ook binnen het ingestelde "
                  "datumvenster",
    )
    applies_to_guests = models.BooleanField(
        default=True,
        help_text="Ook een gegarandeerde plek geven in de publieke gast-deck "
                  "(anonieme bezoekers, geen account)",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'recommendations_deck_boost'
        ordering = ['-start_date', 'id']
        verbose_name = 'Bierhoppen boost'
        verbose_name_plural = 'Bierhoppen boosts'

    def __str__(self):
        state = 'actief' if self.active else 'uit'
        return f"{self.label or self.product_id} ({state}, {self.start_date}–{self.end_date})"

    @classmethod
    def active_for(cls, date):
        """
        Active boosts whose inclusive window contains `date`, ordered by id
        (oldest-created boost first — gives longest-running campaigns
        injection priority when `_inject_boosts`'s MAX_BOOSTS_PER_DECK caps
        how many fit in one deck).
        """
        return cls.objects.filter(
            active=True, start_date__lte=date, end_date__gte=date
        ).order_by('id')
