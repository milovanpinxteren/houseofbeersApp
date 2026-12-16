"""
Bierhoppen — public guest funnel services.

Builds the anonymous one-time deck, records guest swipes against
`GuestSession`/`GuestSwipe` (never `BeerSwipe`), and copies a claimed
session's swipes into `BeerSwipe` for the newly-signed-up member.

Reuses `services_swipe`'s catalogue cache, cold-start picker and
deterministic-shuffle helpers rather than duplicating them — this module only
adds the guest-specific candidate-pool filter (no cooldowns/favorites, there
is no account yet) and the session/claim bookkeeping.
"""

import logging
import secrets

from django.utils import timezone

from . import services_swipe
from .models_guest import GuestSession, GuestSwipe
from .models_swipe import BeerSwipe, DeckBoost

logger = logging.getLogger(__name__)


class DeckLimitReached(Exception):
    """Raised by `extend_guest_session()` when the session's deck is already
    at/over `MAX_GUEST_DECK` — the view turns this into a 400 `deck_limit`."""
    pass

# A guest must have swiped at least this many cards before a pack can be
# built — mirrors the recommender's own need for a minimal feedback signal.
# PO decision 2026-12-15: guests may exit early; 5 is the floor for a usable
# signal.
MIN_SWIPES_FOR_PACK = 5

# How many fresh cards one `extend_guest_session()` call deals.
EXTEND_BATCH = 10

# Hard cap on total deck size across all `/guest/more/` extensions — a
# session must not grow without bound.
MAX_GUEST_DECK = 60


# ---------------------------------------------------------------------------
# Candidate pool (structural filters only — no user-specific history)
# ---------------------------------------------------------------------------

def _guest_candidate_pool(products, cfg) -> list:
    """
    Candidate pool for the anonymous guest deck: the same STRUCTURAL filters
    as `services_swipe._candidate_pool` (excluded tags/types, judgeable beer
    data, image required) but WITHOUT the user-specific parts — there is no
    account yet, so no swipe cooldowns and no favorites exclusion.
    """
    excluded_tags = services_swipe._csv_set(cfg.excluded_tags)
    excluded_types = services_swipe._csv_set(cfg.excluded_product_types)
    excluded_styles = services_swipe._csv_set(cfg.excluded_styles)

    pool = []
    for product in products:
        if product.get('id') is None:
            continue
        tags = {services_swipe._norm(tag) for tag in (product.get('tags') or [])}
        if tags & excluded_tags:
            continue
        if services_swipe._norm(product.get('product_type')) in excluded_types:
            continue
        if services_swipe._norm(services_swipe.product_style(product)) in excluded_styles:
            # e.g. 'Glazen' — see the identical guard in _candidate_pool.
            continue
        if not services_swipe._has_judgeable_data(product):
            continue
        if not (product.get('image_url') or '').strip():
            continue
        pool.append(product)
    return pool


# ---------------------------------------------------------------------------
# Session lifecycle
# ---------------------------------------------------------------------------

def start_guest_session(cfg, campaign_code: str = '') -> tuple:
    """
    Mint a brand-new guest session: a cold-start diversity deck (same picker
    the member feature uses for brand-new members, see
    `services_swipe._cold_start_pick`) over the public candidate pool,
    deterministically shuffled on a freshly-minted token.

    Returns (session, products) where `products` are the ordered rich-product
    dicts backing `session.deck_items`, so the view can build cards straight
    from them without a second cache lookup.

    Raises `services_swipe.CatalogUnavailable` (and persists nothing) when
    the rich product cache/fetch is empty — mirrors
    `get_or_create_deck()`'s guard: a session must never be minted with an
    empty deck just because the catalogue cache happened to be cold.
    """
    products = services_swipe._get_rich_products()
    if not products:
        raise services_swipe.CatalogUnavailable(
            "Rich product catalog is empty — refusing to start a guest session"
        )

    pool = _guest_candidate_pool(products, cfg)
    picked = services_swipe._cold_start_pick(
        pool, cfg.guest_deck_size, cfg.coldstart_max_price
    )

    boosts = [
        boost for boost in DeckBoost.active_for(timezone.localdate())
        if boost.applies_to_guests
    ]
    picked, boosted_ids = services_swipe._inject_boosts(
        picked, pool, boosts, cfg.guest_deck_size
    )

    token = secrets.token_urlsafe(32)
    ordered = services_swipe._deterministic_shuffle(picked, f"guest:{token}")

    deck_items = [
        {'product_id': str(product['id']), 'position': index}
        for index, product in enumerate(ordered)
    ]
    if boosted_ids:
        for item in deck_items:
            if item['product_id'] in boosted_ids:
                item['boosted'] = True

    session = GuestSession.objects.create(
        token=token, campaign_code=campaign_code or '', deck_items=deck_items,
    )
    return session, ordered


def compute_guest_taste(session) -> dict:
    """
    Mirrors `services_swipe.compute_user_taste` but reads this session's
    `GuestSwipe` rows instead of a member's `BeerSwipe` rows — same Laplace
    affinity + liked-price percentile core (`_taste_from_rows`), shared
    rather than duplicated.
    """
    rows = session.swipes.values_list('style', 'verdict', 'price')
    return services_swipe._taste_from_rows(rows)


def extend_guest_session(session, cfg) -> list:
    """
    Deal another `EXTEND_BATCH` of NEW cards onto a guest session's deck —
    the "deal me more" escape hatch for a guest who runs out of cards.

    The deck gets smarter as the guest swipes: with enough signal
    (`services_swipe.COLD_START_SWIPES`), the batch is a scored assembly
    over this session's live taste (mirrors a member's scored deck);
    otherwise (defensively — extension implies the guest already cleared
    `MIN_SWIPES_FOR_PACK`) a cold-start diversity pick.

    Returns the ordered list of NEW rich-product dicts and persists them
    onto `session.deck_items` (continuing positions).

    Raises `DeckLimitReached` when the deck is already at/over
    `MAX_GUEST_DECK`, and `services_swipe.CatalogUnavailable` when the rich
    product cache/fetch is empty — same guard as `start_guest_session()`.
    """
    current_size = len(session.deck_items or [])
    if current_size >= MAX_GUEST_DECK:
        raise DeckLimitReached("Guest deck is already at the hard cap")

    products = services_swipe._get_rich_products()
    if not products:
        raise services_swipe.CatalogUnavailable(
            "Rich product catalog is empty — refusing to extend a guest deck"
        )

    pool = _guest_candidate_pool(products, cfg)
    existing_ids = set(session.product_ids)
    pool = [product for product in pool if str(product['id']) not in existing_ids]

    seed = f"guest-more:{session.token}:{current_size}"
    taste = compute_guest_taste(session)

    if session.swipes.count() >= services_swipe.COLD_START_SWIPES:
        ceiling = services_swipe.price_ceiling(taste, cfg)
        batch = services_swipe._assemble_deck(
            pool, taste, EXTEND_BATCH, None, None, ceiling,
            cfg.price_stretch_slots, seed=seed,
        )
    else:
        batch = services_swipe._cold_start_pick(pool, EXTEND_BATCH, cfg.coldstart_max_price)

    # `pool` already excludes every product already in the session's deck
    # (see above), so a boost already dealt earlier this session is simply
    # not in `pool` here and is silently skipped — no duplicate slot.
    boosts = [
        boost for boost in DeckBoost.active_for(timezone.localdate())
        if boost.applies_to_guests
    ]
    batch, boosted_ids = services_swipe._inject_boosts(batch, pool, boosts, EXTEND_BATCH)

    ordered = services_swipe._deterministic_shuffle(batch, seed)

    new_items = [
        {'product_id': str(product['id']), 'position': current_size + index}
        for index, product in enumerate(ordered)
    ]
    if boosted_ids:
        for item in new_items:
            if item['product_id'] in boosted_ids:
                item['boosted'] = True
    session.deck_items = (session.deck_items or []) + new_items
    session.save(update_fields=['deck_items'])

    return ordered


def record_guest_swipe(session, product_id, verdict):
    """
    Record one guest verdict. Mirrors `services_swipe.record_swipe` but
    against `GuestSwipe`/`GuestSession` instead of `BeerSwipe`/the member's
    persisted daily deck — no cooldowns, no SwipeEvent (GuestSwipe rows ARE
    the record for the guest funnel).

    Returns (remaining_count, completed). Raises ValueError for an unknown
    verdict or a product that isn't in this session's deck (the view turns
    that into a 400).
    """
    product_id = str(product_id)
    if verdict not in services_swipe.VALID_VERDICTS:
        raise ValueError(f"Unknown verdict: {verdict}")
    if product_id not in session.product_ids:
        raise ValueError("Product is not in this session's deck")

    boosted = any(
        str(item.get('product_id')) == product_id and item.get('boosted')
        for item in (session.deck_items or [])
    )

    cached = services_swipe.products_by_id()
    product = cached.get(product_id)
    snapshot = services_swipe._snapshot_from_product(product) if product else {}

    GuestSwipe.objects.update_or_create(
        session=session, product_id=product_id,
        defaults={'verdict': verdict, 'boosted': boosted, **snapshot},
    )

    deck_ids = session.product_ids
    swiped = set(session.swipes.values_list('product_id', flat=True))
    remaining = [pid for pid in deck_ids if pid not in swiped]
    return len(remaining), len(remaining) == 0


def guest_feedback_payload(session) -> dict:
    """`{liked_ids, disliked_ids, skipped_ids}` from this session's swipes,
    most recent first — the recommender feedback shape for contract B."""
    payload = {'liked_ids': [], 'disliked_ids': [], 'skipped_ids': []}
    key = {
        services_swipe.LIKE: 'liked_ids',
        services_swipe.DISLIKE: 'disliked_ids',
        services_swipe.SKIP: 'skipped_ids',
    }
    rows = session.swipes.order_by('-updated_at').values_list('product_id', 'verdict')
    for product_id, verdict in rows:
        bucket = key.get(verdict)
        if bucket:
            payload[bucket].append(str(product_id))
    return payload


# ---------------------------------------------------------------------------
# Claim (session -> member)
# ---------------------------------------------------------------------------

def claim_guest_session(user, session) -> int:
    """
    Copy a guest session's swipes into `BeerSwipe` for `user`.

    A product the member ALREADY has a `BeerSwipe` row for is skipped — the
    member's own row always wins over the pre-signup guest swipe. Returns
    the number of swipes actually imported (new rows only).
    """
    existing_ids = set(
        BeerSwipe.objects.filter(user=user).values_list('product_id', flat=True)
    )
    today = timezone.localdate()
    imported = 0
    for swipe in session.swipes.all():
        if swipe.product_id in existing_ids:
            continue
        BeerSwipe.objects.update_or_create(
            user=user, product_id=swipe.product_id,
            defaults={
                'verdict': swipe.verdict,
                'variant_id': swipe.variant_id,
                'title': swipe.title,
                'vendor': swipe.vendor,
                'price': swipe.price,
                'image_url': swipe.image_url,
                'product_url': swipe.product_url,
                'untappd_rating': swipe.untappd_rating,
                'abv': swipe.abv,
                'style': swipe.style,
                'deck_date': today,
                'boosted': swipe.boosted,
            },
        )
        imported += 1
    return imported
