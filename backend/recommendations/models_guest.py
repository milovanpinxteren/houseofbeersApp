"""
Bierhoppen — public guest funnel.

An anonymous visitor swipes ONE deck (no account), asks for a recommended
pack within a euro budget, and can later claim their swipes on signup.

DELIBERATE deviation from the member feature: guest swipes live in their OWN
table (`GuestSwipe`), never in `BeerSwipe`. `BeerSwipe`/`SwipeEvent`/
`SwipeDeck` and their user FKs are NOT touched by this module — claiming a
session COPIES rows into `BeerSwipe` instead of reassigning a foreign key, so
there is zero migration risk on the live member swipe tables. No PII is
stored here; a session is identified only by its opaque, server-minted
`token`.

Star-imported at the end of `recommendations/models.py` (same idiom as
`models_swipe`), so `from recommendations.models import GuestSession` works.
"""

from django.conf import settings
from django.db import models

from .models_swipe import BeerSwipe


class GuestSession(models.Model):
    """
    One anonymous visitor's swipe session.

    `token` is minted server-side (`secrets.token_urlsafe(32)`, see
    `services_guest.start_guest_session()`) and handed to the client, which
    holds onto it (e.g. localStorage on the PWA) to keep swiping and to claim
    the session on signup later.
    """

    token = models.CharField(max_length=64, unique=True)
    campaign_code = models.CharField(max_length=64, blank=True)
    # [{"product_id": "123", "position": 0}, ...] — same shape as SwipeDeck.items
    deck_items = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)
    claimed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='claimed_guest_sessions',
    )
    claimed_at = models.DateTimeField(null=True, blank=True)

    # Funnel timestamps — stamped once (never overwritten) by the views that
    # observe each step, for the Bierhoppen guest funnel on the analytics
    # dashboard: started (created_at) -> pack_built_at -> cart_opened_at ->
    # claimed_at.
    pack_built_at = models.DateTimeField(null=True, blank=True)
    cart_opened_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'recommendations_guest_session'
        verbose_name = 'Bierhoppen gastsessie'
        verbose_name_plural = 'Bierhoppen gastsessies'

    def __str__(self):
        state = f"claimed by {self.claimed_by.email}" if self.claimed_by_id else 'unclaimed'
        return f"Guest {self.token[:8]}... ({state})"

    @property
    def product_ids(self) -> list:
        """Deck product ids in deck order."""
        items = sorted(
            (self.deck_items or []),
            key=lambda item: item.get('position', 0),
        )
        return [str(item.get('product_id')) for item in items if item.get('product_id')]


class GuestSwipe(models.Model):
    """
    One row per (session, product) — the latest verdict wins, mirroring
    `BeerSwipe`. Lives in its own table; claiming a session copies these rows
    into `BeerSwipe` for the newly-signed-up member (see
    `services_guest.claim_guest_session()`).
    """

    session = models.ForeignKey(
        GuestSession,
        on_delete=models.CASCADE,
        related_name='swipes',
    )
    product_id = models.CharField(max_length=50)  # Shopify product id, as string
    verdict = models.CharField(max_length=10, choices=BeerSwipe.VERDICT_CHOICES)

    # Snapshot of the card as served (mirrors BeerSwipe)
    variant_id = models.CharField(max_length=50, blank=True)
    title = models.CharField(max_length=255, blank=True)
    vendor = models.CharField(max_length=255, blank=True)
    price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    image_url = models.URLField(max_length=500, blank=True)
    product_url = models.URLField(max_length=500, blank=True)
    untappd_rating = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    abv = models.DecimalField(max_digits=4, decimal_places=1, null=True, blank=True)
    style = models.CharField(max_length=100, blank=True)
    boosted = models.BooleanField(
        default=False,
        help_text="Of de LAATSTE keer dat deze kaart werd geserveerd een "
                  "actieve DeckBoost was — mirrors BeerSwipe.boosted",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'recommendations_guest_swipe'
        unique_together = ['session', 'product_id']
        ordering = ['-updated_at']
        verbose_name = 'Bierhoppen gast-swipe'
        verbose_name_plural = 'Bierhoppen gast-swipes'

    def __str__(self):
        return f"session {self.session_id} - {self.product_id} ({self.verdict})"
