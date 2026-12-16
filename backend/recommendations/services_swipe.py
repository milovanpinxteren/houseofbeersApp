"""
Bierhoppen deck composition, swipe recording and taste distillation.

Everything here is local: no external calls in the request path. Card data
comes from the rich product cache (see RICH_PRODUCT_CACHE_KEY) that the
hourly Shopify catalogue refresh warms.
"""

import logging
import random
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.core.cache import cache
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .models import Favorite
from .models_swipe import (BeerSwipe, DeckBoost, SwipeDeck, SwipeEvent,
                           SwipeSettings, UserTasteProfile)

logger = logging.getLogger(__name__)

# Rich catalogue cache — produced by ShopifyService.get_active_products_rich()
# and warmed by the hourly catalogue refresh task. Only purchasable products
# are in it. This key is a contract with the producer; do not rename.
RICH_PRODUCT_CACHE_KEY = 'recommendations:shopify_active_products_rich:v1'
RICH_PRODUCT_CACHE_TTL = 60 * 60 * 2  # 2 hours, same semantics as the lean cache

# Negative cache: set after a failed inline catalog fetch so that, while the
# rich cache is cold, every deck request doesn't re-walk the whole Shopify
# catalog and burn the GraphQL throttle budget (observed live 2026-12-14:
# repeated cold-cache walks got THROTTLED). The hourly beat warm calls
# get_active_products_rich() directly and is not affected by this flag.
RICH_FETCH_FAILED_KEY = 'recommendations:rich_fetch_failed'
RICH_FETCH_FAILED_TTL = 60 * 5

# A member with fewer than this many swipes gets the diversity lineup instead
# of a scored deck — deck one exists to cover the style space, not to guess.
COLD_START_SWIPES = 5

# "New arrival" horizon for the novelty component / wildcard slots.
NOVELTY_DAYS = 60

# Deck composition (proportions of deck_size); exploit gets the remainder.
EXPLORE_SHARE = 0.25
WILDCARD_SHARE = 0.15

LIKE = BeerSwipe.VERDICT_LIKE
DISLIKE = BeerSwipe.VERDICT_DISLIKE
SKIP = BeerSwipe.VERDICT_SKIP
VALID_VERDICTS = {LIKE, DISLIKE, SKIP}

FEEDBACK_CAP = 1000
LIKED_LIST_CAP = 500


class CatalogUnavailable(Exception):
    """
    Raised by get_or_create_deck() when the rich product cache/fetch came
    back EMPTY — i.e. the whole catalog is unavailable, not just this
    member's candidate pool. A deck must never be persisted in that case:
    SwipeDeck rows are keyed by (user, date) and looked up before any new
    generation attempt, so a 0-item deck minted during an outage would stick
    for the rest of the day even after the cache/catalog heals. Callers
    should respond as if the feature were off for that one request and let
    the next request try again.
    """
    pass


# ---------------------------------------------------------------------------
# Rich product cache
# ---------------------------------------------------------------------------

def _get_rich_products() -> list:
    """Active, purchasable shop products with metafields (cached)."""
    products = cache.get(RICH_PRODUCT_CACHE_KEY)
    if products is None:
        if cache.get(RICH_FETCH_FAILED_KEY):
            # A fetch just failed; don't re-walk the catalog on every
            # request while Shopify is throttling/unavailable.
            return []
        from users.services.shopify import ShopifyService
        try:
            products = ShopifyService().get_active_products_rich()
        except Exception as exc:  # pragma: no cover - transport failure
            logger.warning(f"Rich catalogue fetch failed: {exc}")
            products = []
        if products:
            # Never cache an empty list — it usually means the fetch failed,
            # and we'd pin the failure for the whole TTL.
            cache.set(RICH_PRODUCT_CACHE_KEY, products, RICH_PRODUCT_CACHE_TTL)
        else:
            cache.set(RICH_FETCH_FAILED_KEY, True, RICH_FETCH_FAILED_TTL)
    return products or []


def products_by_id() -> dict:
    """Rich products keyed by stringified Shopify product id."""
    return {
        str(product.get('id')): product
        for product in _get_rich_products()
        if product.get('id') is not None
    }


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def product_style(product) -> str:
    """Display style of a rich product (product_type is the fallback)."""
    return (product.get('style') or product.get('product_type') or '').strip()


def _norm(value) -> str:
    return (value or '').strip().lower()


def _csv_set(raw) -> set:
    return {part.strip().lower() for part in (raw or '').split(',') if part.strip()}


def _decimal(value):
    if value in (None, ''):
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None


def _float(value):
    if value in (None, ''):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _clamp(value, low=0.0, high=1.0):
    return max(low, min(high, value))


def _created_ts(product) -> float:
    """Epoch seconds of a product's created_at; 0.0 when unknown."""
    raw = product.get('created_at')
    if not raw:
        return 0.0
    parsed = parse_datetime(raw) if isinstance(raw, str) else raw
    if parsed is None:
        return 0.0
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, timezone.get_default_timezone())
    return parsed.timestamp()


def _quality(product) -> float:
    """Untappd rating normalized to 0..1; missing rating is neutral."""
    rating = _float(product.get('untappd_rating'))
    if rating is None:
        return 0.5
    return _clamp((rating - 2.5) / 2.5)


def _novelty(product, now=None) -> float:
    ts = _created_ts(product)
    if not ts:
        return 0.0
    now = now or timezone.now()
    return 1.0 if ts >= (now - timedelta(days=NOVELTY_DAYS)).timestamp() else 0.0


def _snapshot_from_product(product) -> dict:
    """The BeerSwipe snapshot fields for a rich product."""
    return {
        'variant_id': str(product.get('variant_id') or '')[:50],
        'title': (product.get('title') or '')[:255],
        'vendor': (product.get('vendor') or '')[:255],
        'price': _decimal(product.get('price')),
        'image_url': (product.get('image_url') or '')[:500],
        'product_url': (product.get('product_url') or '')[:500],
        'untappd_rating': _decimal(product.get('untappd_rating')),
        'abv': _decimal(product.get('abv')),
        'style': product_style(product)[:100],
    }


# ---------------------------------------------------------------------------
# Taste (live, from the raw swipes)
# ---------------------------------------------------------------------------

def _taste_from_rows(rows) -> dict:
    """
    Shared core of `compute_user_taste()`: per-style like-rate with Laplace
    smoothing over an iterable of `(style, verdict, price)` rows. Skips are
    counted as observations (they tell us the style was seen) but excluded
    from the like-rate itself.

    Also carries a `price` bucket (`{'count', 'p50', 'p90'}`) distilled from
    liked beers' snapshot prices — the input to `price_ceiling()` below.

    Extracted so the guest funnel's `services_guest.compute_guest_taste()`
    can reuse the exact same logic over `GuestSwipe` rows instead of
    `BeerSwipe` rows, without duplicating it.
    """
    styles = {}
    totals = {LIKE: 0, DISLIKE: 0, SKIP: 0}
    liked_prices = []

    for style, verdict, price in rows:
        key = _norm(style)
        bucket = styles.setdefault(key, {'likes': 0, 'dislikes': 0, 'skips': 0})
        if verdict == LIKE:
            bucket['likes'] += 1
            if price is not None:
                liked_prices.append(float(price))
        elif verdict == DISLIKE:
            bucket['dislikes'] += 1
        else:
            bucket['skips'] += 1
        if verdict in totals:
            totals[verdict] += 1

    for bucket in styles.values():
        bucket['observations'] = bucket['likes'] + bucket['dislikes'] + bucket['skips']
        bucket['affinity'] = (bucket['likes'] + 1) / (bucket['likes'] + bucket['dislikes'] + 2)

    price = {'count': 0, 'p50': None, 'p90': None}
    if liked_prices:
        liked_prices.sort()
        price = {
            'count': len(liked_prices),
            'p50': _percentile(liked_prices, 0.5),
            'p90': _percentile(liked_prices, 0.9),
        }

    return {
        'styles': styles,
        'totals': totals,
        'total_swipes': sum(totals.values()),
        'price': price,
    }


def compute_user_taste(user) -> dict:
    """
    Per-style like-rate with Laplace smoothing, from one query over the
    user's swipes. See `_taste_from_rows()` for the shared core.
    """
    rows = BeerSwipe.objects.filter(user=user).values_list(
        'style', 'verdict', 'price'
    )
    return _taste_from_rows(rows)


def _affinity(product, taste) -> float:
    bucket = taste['styles'].get(_norm(product_style(product)))
    return bucket['affinity'] if bucket else 0.5


# A liked-price sample this small is too noisy to anchor a ceiling on —
# below it we stay on the admin-configured cold-start price.
MIN_LIKED_PRICES_FOR_CEILING = 5

# How far above the 90th-percentile liked price the ceiling is allowed to
# grow — tolerance proven by likes earns room, but not unbounded room.
PRICE_CEILING_STRETCH = Decimal('1.4')


def price_ceiling(taste, cfg) -> Decimal:
    """
    A member's price comfort ceiling: the admin-configured cold-start price
    until enough likes exist to measure real tolerance, then whichever is
    higher of that floor and 1.4x their liked-price p90 — the ceiling only
    grows from proven tolerance, never shrinks below the configured floor.
    """
    price = taste.get('price') or {}
    if price.get('count', 0) < MIN_LIKED_PRICES_FOR_CEILING or price.get('p90') is None:
        return cfg.coldstart_max_price
    return max(cfg.coldstart_max_price, Decimal(str(price['p90'])) * PRICE_CEILING_STRETCH)


def _price_fit(product, ceiling: Decimal) -> float:
    """
    1.0 when the price is unknown or within the ceiling; otherwise a smooth
    decay (ceiling/price) so a modestly expensive beer is barely penalized
    while a wildly expensive one is pushed hard to the bottom.
    """
    price = _decimal(product.get('price'))
    if price is None or price <= ceiling:
        return 1.0
    if price <= 0:  # pragma: no cover - defensive, Shopify prices are > 0
        return 1.0
    return float(ceiling / price)


def _is_stretch(product, ceiling: Decimal) -> bool:
    """A card priced above the member's comfort ceiling."""
    price = _decimal(product.get('price'))
    return price is not None and price > ceiling


def _score(product, taste, ceiling: Decimal, now=None) -> float:
    return (
        0.45 * _affinity(product, taste)
        + 0.25 * _quality(product)
        + 0.15 * _novelty(product, now)
        + 0.15 * _price_fit(product, ceiling)
    )


# ---------------------------------------------------------------------------
# Deck composition
# ---------------------------------------------------------------------------

def _has_judgeable_data(product) -> bool:
    """
    A card with no style, no abv AND no untappd rating carries nothing a
    member can react to as a beer — this is how pure glassware/merch slips
    through the structural (requires_shipping) filter undetected (e.g.
    "3 Fonteinen glas groot": empty style, no abv, no untappd data). Title
    matching is deliberately NOT used here: many REAL beers have
    "glas"/"glass" in the title.
    """
    return bool(
        product_style(product)
        or product.get('abv') is not None
        or product.get('untappd_rating') is not None
    )


def _candidate_pool(user, products, cfg) -> list:
    """Rich products minus everything this member should not see today."""
    excluded_tags = _csv_set(cfg.excluded_tags)
    excluded_types = _csv_set(cfg.excluded_product_types)
    excluded_styles = _csv_set(cfg.excluded_styles)
    now = timezone.now()
    skipped_min_data = 0
    skipped_no_image = 0

    blocked = set()
    rows = BeerSwipe.objects.filter(user=user).values_list(
        'product_id', 'verdict', 'updated_at'
    )
    for product_id, verdict, updated_at in rows:
        if verdict == LIKE:
            # Likes never return to the deck — they live in the liked list.
            blocked.add(str(product_id))
        elif verdict == DISLIKE:
            if updated_at > now - timedelta(days=cfg.dislike_cooldown_days):
                blocked.add(str(product_id))
        elif verdict == SKIP:
            if updated_at > now - timedelta(days=cfg.skip_cooldown_days):
                blocked.add(str(product_id))

    favorite_variants = set(
        Favorite.objects.filter(user=user)
        .exclude(variant_id='')
        .values_list('variant_id', flat=True)
    )

    pool = []
    for product in products:
        if product.get('id') is None:
            continue
        product_id = str(product['id'])
        if product_id in blocked:
            continue
        tags = {_norm(tag) for tag in (product.get('tags') or [])}
        if tags & excluded_tags:
            continue
        if _norm(product.get('product_type')) in excluded_types:
            continue
        if _norm(product_style(product)) in excluded_styles:
            # e.g. 'Glazen' — merch that masquerades as a beer STYLE and
            # would otherwise earn a cold-start slot per style bucket.
            continue
        variant_id = str(product.get('variant_id') or '')
        if variant_id and variant_id in favorite_variants:
            # Already a known like.
            continue
        if not _has_judgeable_data(product):
            skipped_min_data += 1
            continue
        if not (product.get('image_url') or '').strip():
            skipped_no_image += 1
            continue
        pool.append(product)

    if skipped_min_data:
        logger.info(
            f"_candidate_pool: skipped {skipped_min_data} product(s) with no "
            "judgeable beer data (no style/abv/untappd rating)"
        )
    if skipped_no_image:
        logger.info(
            f"_candidate_pool: skipped {skipped_no_image} product(s) with no "
            "image_url"
        )
    return pool


def _group_by_style(products) -> dict:
    grouped = {}
    for product in products:
        grouped.setdefault(_norm(product_style(product)), []).append(product)
    return grouped


def _round_robin(style_order, by_style, picked_ids, out, limit):
    """Take the rank-N best of each style in turn until `limit` is reached."""
    rank = 0
    while len(out) < limit:
        progressed = False
        for style in style_order:
            if len(out) >= limit:
                break
            bucket = by_style.get(style) or []
            if rank < len(bucket):
                progressed = True
                candidate = bucket[rank]
                product_id = str(candidate['id'])
                if product_id not in picked_ids:
                    picked_ids.add(product_id)
                    out.append(candidate)
        if not progressed:
            break
        rank += 1
    return out


def _cold_start_pick(pool, deck_size, ceiling: Decimal) -> list:
    """
    Diversity sampler: the highest-rated beer of each style, biggest styles
    first; second-best per style once the styles run out.

    Operates ONLY on the <=ceiling subset of the pool (PO: new members
    start cheap; no stretch slots in cold start). A product with unknown
    price counts as affordable (see `_is_stretch`). If the affordable
    subset is short of `deck_size`, backfill from the remaining
    (above-ceiling) pool cheapest-first rather than leaving the deck short.
    """
    affordable = [p for p in pool if not _is_stretch(p, ceiling)]

    by_style = _group_by_style(affordable)
    for bucket in by_style.values():
        bucket.sort(key=lambda p: (-_quality(p), str(p['id'])))
    style_order = sorted(by_style, key=lambda s: (-len(by_style[s]), s))

    picked, picked_ids = [], set()
    _round_robin(style_order, by_style, picked_ids, picked,
                 min(deck_size, len(affordable)))

    target = min(deck_size, len(pool))
    if len(picked) < target:
        backfill = [p for p in pool if str(p['id']) not in picked_ids]
        backfill.sort(key=lambda p: (_decimal(p.get('price')) or Decimal('0'), str(p['id'])))
        for product in backfill:
            if len(picked) >= target:
                break
            picked_ids.add(str(product['id']))
            picked.append(product)

    return picked


def _enforce_stretch_cap(picked, scored_pool, ceiling: Decimal, stretch_slots: int) -> list:
    """
    Cap how many above-ceiling ("stretch") cards survive in a scored deck.

    Only cards with untappd_rating >= 4.0 may occupy a stretch slot — an
    unrated card never qualifies. Among qualifying stretch cards, the
    highest-rated `stretch_slots` survive; every other stretch card is
    swapped for the next-best unpicked <=ceiling candidate from
    `scored_pool` (already score-sorted) when one is available. When
    replacements run out, the remaining excess stays in the deck — an
    oversized stretch beats an undersized deck.
    """
    stretch = [p for p in picked if _is_stretch(p, ceiling)]
    if not stretch:
        return picked

    qualifying = [
        p for p in stretch
        if (_float(p.get('untappd_rating')) or -1) >= 4.0
    ]
    qualifying.sort(key=lambda p: (-_float(p['untappd_rating']), str(p['id'])))
    keep_ids = {str(p['id']) for p in qualifying[:stretch_slots]}

    # Worst-qualified-first so, if replacements run short, the stretch
    # cards left behind are the "least bad" (closest to qualifying).
    drop_candidates = [p for p in stretch if str(p['id']) not in keep_ids]
    if not drop_candidates:
        return picked
    drop_candidates.sort(key=lambda p: (_float(p.get('untappd_rating')) or -1, str(p['id'])))

    picked_ids = {str(p['id']) for p in picked}
    replacements = [
        p for p in scored_pool
        if str(p['id']) not in picked_ids and not _is_stretch(p, ceiling)
    ]

    kept = list(picked)
    for drop_product, replacement in zip(drop_candidates, replacements):
        kept = [p for p in kept if str(p['id']) != str(drop_product['id'])]
        kept.append(replacement)
        picked_ids.add(str(replacement['id']))

    return kept


def _assemble_deck(pool, taste, deck_size, user, date, ceiling: Decimal,
                   stretch_slots: int, seed: str = None) -> list:
    """~60% exploit / ~25% explore / ~15% wildcard, deduped, then the
    price-stretch cap is enforced on the assembled deck.

    `seed`, when given, replaces the default `f"wild:{user.id}:{date.isoformat()}"`
    wildcard-shuffle seed — the guest funnel's `services_guest.extend_guest_session()`
    has no user/date (anonymous), only a session token + running deck size, and
    passes `user=None, date=None` along with its own seed.
    """
    if deck_size <= 0 or not pool:
        return []

    now = timezone.now()
    scored = sorted(pool, key=lambda p: (-_score(p, taste, ceiling, now), str(p['id'])))
    target = min(deck_size, len(pool))

    explore_n = int(deck_size * EXPLORE_SHARE)
    wildcard_n = int(deck_size * WILDCARD_SHARE)
    exploit_n = deck_size - explore_n - wildcard_n  # remainder goes to exploit

    picked, picked_ids = [], set()

    def add(product, limit):
        product_id = str(product['id'])
        if len(picked) >= limit or product_id in picked_ids:
            return
        picked_ids.add(product_id)
        picked.append(product)

    # 1. Exploit — best scored
    for product in scored:
        if len(picked) >= min(exploit_n, target):
            break
        add(product, target)

    # 2. Explore — styles this member has the fewest observations for,
    #    highest-quality candidate per style, distinct styles first.
    remaining = [p for p in scored if str(p['id']) not in picked_ids]
    by_style = _group_by_style(remaining)
    for bucket in by_style.values():
        bucket.sort(key=lambda p: (-_quality(p), str(p['id'])))
    style_order = sorted(
        by_style,
        key=lambda s: (taste['styles'].get(s, {}).get('observations', 0), s),
    )
    _round_robin(style_order, by_style, picked_ids, picked,
                 min(len(picked) + explore_n, target))

    # 3. Wildcard — new arrivals first, then deterministic random.
    remaining = [p for p in scored if str(p['id']) not in picked_ids]
    arrivals = sorted(
        (p for p in remaining if _novelty(p, now)),
        key=lambda p: (-_created_ts(p), str(p['id'])),
    )
    for product in arrivals:
        if len(picked) >= target:
            break
        add(product, target)

    if len(picked) < target:
        rest = [p for p in scored if str(p['id']) not in picked_ids]
        wild_seed = seed if seed is not None else f"wild:{user.id}:{date.isoformat()}"
        random.Random(wild_seed).shuffle(rest)
        for product in rest:
            if len(picked) >= target:
                break
            add(product, target)

    return _enforce_stretch_cap(picked, scored, ceiling, stretch_slots)


def _deterministic_shuffle(cards, seed: str) -> list:
    """
    Deterministic shuffle for the given seed (stable per seed, but doesn't
    look sorted by score), then one best-effort pass pulling adjacent
    same-style cards apart.

    Shared by `_order_deck` (member decks, seeded on user+date) and the
    guest funnel's deck (seeded on the anonymous session token — see
    `services_guest.py`).
    """
    cards = list(cards)
    random.Random(seed).shuffle(cards)

    for i in range(1, len(cards)):
        if _norm(product_style(cards[i])) != _norm(product_style(cards[i - 1])):
            continue
        previous = _norm(product_style(cards[i - 1]))
        for j in range(i + 1, len(cards)):
            if _norm(product_style(cards[j])) == previous:
                continue
            # Don't create a new clash at j.
            if j + 1 < len(cards) and _norm(product_style(cards[j + 1])) == _norm(product_style(cards[i])):
                continue
            cards[i], cards[j] = cards[j], cards[i]
            break
    return cards


def _order_deck(cards, user, date) -> list:
    """Deterministic shuffle seeded on this member's user id + deck date."""
    return _deterministic_shuffle(cards, f"{user.id}:{date.isoformat()}")


# Hard cap on how many DeckBoost campaigns can occupy slots in one deck —
# the feature guarantees a slot, not the whole deck.
MAX_BOOSTS_PER_DECK = 2


def _inject_boosts(picked, pool, boosts, deck_size) -> tuple:
    """
    Guarantee a slot for each active `DeckBoost` whose product survives the
    ALREADY-FILTERED candidate pool `pool` — cooldowns, excluded tags/
    types/styles, image and judgeable-data requirements, stock, all apply
    for free because a boost whose product isn't in `pool` is silently
    skipped here, never force-added.

    Shared by the member deck (`get_or_create_deck`) and the guest funnel
    (`services_guest.start_guest_session` / `extend_guest_session`). Call
    this BEFORE the deterministic shuffle (`_order_deck` /
    `_deterministic_shuffle`) so the boosted card's final position is
    random, same as any other card.

    Processes `boosts` in the given order (`DeckBoost.active_for()` sorts
    oldest-first) up to `MAX_BOOSTS_PER_DECK` successfully-injected boosts
    — a boost whose product isn't in the pool doesn't count against that
    cap, it's simply absent from this deck.

    For each surviving boost:
      - already in `picked` -> just flag it (no duplicate slot spent);
      - room left (`len(picked) < deck_size`) -> append it;
      - otherwise -> bump the LAST card in `picked` that isn't itself
        boosted. `picked` is desirability-descending after `_assemble_deck`
        (exploit/explore/wildcard, scored best-first) so the last card is
        the weakest — verified by reading `_assemble_deck`'s `add()`
        order. `_cold_start_pick`'s round-robin-by-style output has no such
        desirability ordering (it interleaves styles, best-of-each-style
        first, so the tail is "deepest style rank" rather than "worst
        card") — replacing its last slot is still acceptable per the spec
        (an oversized/undersized deck is worse than bumping an arbitrary
        card), it just isn't guaranteed to bump the *weakest* cold-start
        card specifically.

    Returns `(new_picked, boosted_ids)` — `boosted_ids` is the set of
    (string) product ids that ended up boosted in the returned deck, for
    the caller to flag in the stored item dicts.
    """
    if not boosts:
        return picked, set()

    pool_by_id = {str(p['id']): p for p in pool}
    picked = list(picked)
    picked_ids = {str(p['id']): index for index, p in enumerate(picked)}
    boosted_ids = set()

    injected = 0
    for boost in boosts:
        if injected >= MAX_BOOSTS_PER_DECK:
            break
        product_id = str(boost.product_id)
        product = pool_by_id.get(product_id)
        if product is None:
            # Not eligible today (filters, cooldown, sold out, ...) — a
            # boost never bypasses the normal pool.
            continue

        injected += 1
        boosted_ids.add(product_id)

        if product_id in picked_ids:
            continue  # already dealt this deck; just flagged above

        if len(picked) < deck_size:
            picked_ids[product_id] = len(picked)
            picked.append(product)
            continue

        replace_at = None
        for i in range(len(picked) - 1, -1, -1):
            if str(picked[i]['id']) not in boosted_ids:
                replace_at = i
                break
        if replace_at is None:
            # Every slot is already boosted (MAX_BOOSTS_PER_DECK <=
            # deck_size in practice) — nothing sane left to bump.
            continue

        del picked_ids[str(picked[replace_at]['id'])]
        picked[replace_at] = product
        picked_ids[product_id] = replace_at

    return picked, boosted_ids


def get_or_create_deck(user, date=None) -> SwipeDeck:
    """
    Today's deck for this member — generated once and persisted, so a
    refresh never reshuffles it.

    Raises CatalogUnavailable (and persists nothing) when the rich product
    cache/fetch is empty — i.e. the CATALOG itself is unavailable (cold
    cache + a failed Shopify fetch). An empty candidate POOL for this
    specific member because they've swiped the whole healthy catalog is a
    legitimate, different case and still produces (and persists) a deck as
    usual, possibly a short or empty one.
    """
    date = date or timezone.localdate()

    existing = SwipeDeck.objects.filter(user=user, date=date).first()
    if existing:
        return existing

    products = _get_rich_products()
    if not products:
        raise CatalogUnavailable(
            "Rich product catalog is empty — refusing to persist an empty "
            "SwipeDeck for this date"
        )

    cfg = SwipeSettings.load()
    pool = _candidate_pool(user, products, cfg)
    taste = compute_user_taste(user)
    ceiling = price_ceiling(taste, cfg)

    if taste['total_swipes'] < COLD_START_SWIPES:
        picked = _cold_start_pick(pool, cfg.deck_size, ceiling)
    else:
        picked = _assemble_deck(pool, taste, cfg.deck_size, user, date,
                                ceiling, cfg.price_stretch_slots)

    boosts = DeckBoost.active_for(date)
    picked, boosted_ids = _inject_boosts(picked, pool, boosts, cfg.deck_size)

    picked = _order_deck(picked, user, date)
    items = [
        {'product_id': str(product['id']), 'position': index}
        for index, product in enumerate(picked)
    ]
    if boosted_ids:
        for item in items:
            if item['product_id'] in boosted_ids:
                item['boosted'] = True

    deck, created = SwipeDeck.objects.get_or_create(
        user=user, date=date, defaults={'items': items}
    )
    if created:
        _maybe_attach_gift(deck, user, date, items)
    return deck


def _maybe_attach_gift(deck, user, date, items):
    """
    Offer a Bierhoppen gift on a BRAND NEW deck only (never re-rolled on a
    refetch). A bug here must never break deck generation — same philosophy
    as the campaigns sync hook in loyalty/services/points.py.
    """
    try:
        from loyalty.services.gifts import offer_gift_for_deck

        award = offer_gift_for_deck(user, date)
        if award is None:
            return
        deck.gift_award = award
        deck.gift_position = random.Random(
            f"giftpos:{user.id}:{date.isoformat()}"
        ).randrange(max(len(items), 1) + 1)
        deck.save(update_fields=['gift_award', 'gift_position'])
    except Exception:
        logger.exception(
            f"Bierhoppen gift offer failed for user={user.id} date={date.isoformat()}"
        )


# ---------------------------------------------------------------------------
# Recording swipes
# ---------------------------------------------------------------------------

def deck_state(user, deck, cached=None):
    """
    (remaining_count, completed) for a deck, plus the swiped ids.

    Deck entries that vanished from the catalogue (sold out overnight) are
    dropped: they are not servable, so they must not keep the deck open.
    """
    cached = products_by_id() if cached is None else cached
    deck_ids = deck.product_ids
    swiped = set(
        BeerSwipe.objects.filter(
            user=user, product_id__in=deck_ids, deck_date=deck.date
        ).values_list('product_id', flat=True)
    )
    remaining = [
        product_id for product_id in deck_ids
        if product_id not in swiped and product_id in cached
    ]
    return remaining, swiped


def _maybe_complete(deck, remaining) -> bool:
    if remaining or not (deck.items or []):
        return bool(deck.completed_at)
    if not deck.completed_at:
        deck.completed_at = timezone.now()
        deck.save(update_fields=['completed_at'])
    return True


def record_swipe(user, product_id, verdict, date=None):
    """
    Record one verdict. The product must be in today's deck.

    Returns (remaining_count, completed, position) — `position` is the
    card's 0-based position in today's deck.
    Raises ValueError for an unknown verdict or a product that isn't in
    today's deck (the view turns that into a 400).
    """
    product_id = str(product_id)
    if verdict not in VALID_VERDICTS:
        raise ValueError(f"Unknown verdict: {verdict}")

    today = date or timezone.localdate()
    try:
        deck = get_or_create_deck(user, today)
    except CatalogUnavailable as exc:
        # Surface through the same ValueError->400 path the view already
        # has, rather than adding a second error shape for this endpoint.
        raise ValueError(str(exc)) from exc
    if product_id not in deck.product_ids:
        raise ValueError("Product is not in today's deck")
    position = deck.product_ids.index(product_id)
    boosted = any(
        str(item.get('product_id')) == product_id and item.get('boosted')
        for item in (deck.items or [])
    )

    cached = products_by_id()
    product = cached.get(product_id)
    snapshot = _snapshot_from_product(product) if product else {}

    with transaction.atomic():
        swipe = BeerSwipe.objects.filter(user=user, product_id=product_id).first()
        if swipe is None:
            swipe = BeerSwipe.objects.create(
                user=user,
                product_id=product_id,
                verdict=verdict,
                deck_date=today,
                boosted=boosted,
                **snapshot,
            )
        else:
            swipe.verdict = verdict
            swipe.boosted = boosted
            for field, value in snapshot.items():
                setattr(swipe, field, value)
            if swipe.deck_date != today:
                # A new deck day for this card — count the extra appearance.
                swipe.times_swiped += 1
                swipe.deck_date = today
            swipe.save()

        _append_event(swipe, verdict, today, SwipeEvent.SOURCE_DECK, boosted=boosted)

    remaining, _swiped = deck_state(user, deck, cached)
    completed = _maybe_complete(deck, remaining)
    return len(remaining), completed, position


def _append_event(swipe, verdict, deck_date, source, boosted=False):
    """Append-only raw history. Never raises into the swipe path."""
    try:
        SwipeEvent.objects.create(
            user_id=swipe.user_id,
            product_id=swipe.product_id,
            verdict=verdict,
            deck_date=deck_date,
            style=swipe.style or '',
            vendor=swipe.vendor or '',
            abv=swipe.abv,
            price=swipe.price,
            untappd_rating=swipe.untappd_rating,
            source=source,
            boosted=boosted,
        )
    except Exception as exc:  # pragma: no cover - log only, never break a swipe
        logger.warning(f"Failed to append SwipeEvent for {swipe.product_id}: {exc}")


def unlike(user, product_id):
    """
    "Unlike" from the liked list: the row flips to `skip` so the beer may
    return to the deck after the skip cooldown. Returns the row, or None
    when the member has no like for that product.
    """
    product_id = str(product_id)
    swipe = BeerSwipe.objects.filter(
        user=user, product_id=product_id, verdict=LIKE
    ).first()
    if swipe is None:
        return None

    swipe.verdict = SKIP
    swipe.save(update_fields=['verdict', 'updated_at'])
    _append_event(swipe, SKIP, swipe.deck_date, SwipeEvent.SOURCE_UNLIKE)
    return swipe


# ---------------------------------------------------------------------------
# Taste profile (nightly distillation)
# ---------------------------------------------------------------------------

def _percentile(values, fraction) -> float:
    """Nearest-rank percentile over a sorted list of floats."""
    if not values:
        return 0.0
    index = int(round(fraction * (len(values) - 1)))
    return float(values[min(max(index, 0), len(values) - 1)])


def recompute_taste_profile(user) -> UserTasteProfile:
    """Distil ALL of a member's swipes into their stored taste profile."""
    style_affinity = {}
    brewery_affinity = {}
    liked_abv = []
    liked_prices = []
    totals = {LIKE: 0, DISLIKE: 0, SKIP: 0}

    rows = BeerSwipe.objects.filter(user=user).values_list(
        'style', 'verdict', 'abv', 'vendor', 'price'
    )
    for style, verdict, abv, vendor, price in rows:
        key = (style or '').strip() or 'onbekend'
        bucket = style_affinity.setdefault(
            key, {'likes': 0, 'dislikes': 0, 'skips': 0, 'affinity': 0.5}
        )
        if verdict == LIKE:
            bucket['likes'] += 1
            totals[LIKE] += 1
            if vendor:
                brewery_affinity[vendor] = brewery_affinity.get(vendor, 0) + 1
            if abv is not None:
                liked_abv.append(float(abv))
            if price is not None:
                liked_prices.append(float(price))
        elif verdict == DISLIKE:
            bucket['dislikes'] += 1
            totals[DISLIKE] += 1
        elif verdict == SKIP:
            bucket['skips'] += 1
            totals[SKIP] += 1

    for bucket in style_affinity.values():
        bucket['affinity'] = round(
            (bucket['likes'] + 1) / (bucket['likes'] + bucket['dislikes'] + 2), 4
        )

    abv_pref = {}
    if liked_abv:
        liked_abv.sort()
        abv_pref = {
            'mean': round(sum(liked_abv) / len(liked_abv), 2),
            'p25': round(_percentile(liked_abv, 0.25), 2),
            'p75': round(_percentile(liked_abv, 0.75), 2),
        }

    price_pref = {}
    if liked_prices:
        liked_prices.sort()
        price_pref = {
            'p50': round(_percentile(liked_prices, 0.5), 2),
            'p90': round(_percentile(liked_prices, 0.9), 2),
            'count': len(liked_prices),
        }

    profile, _created = UserTasteProfile.objects.update_or_create(
        user=user,
        defaults={
            'style_affinity': style_affinity,
            'abv_pref': abv_pref,
            'brewery_affinity': brewery_affinity,
            'price_pref': price_pref,
            'total_likes': totals[LIKE],
            'total_dislikes': totals[DISLIKE],
            'total_skips': totals[SKIP],
            'computed_at': timezone.now(),
        },
    )
    return profile


# ---------------------------------------------------------------------------
# Recommender feedback
# ---------------------------------------------------------------------------

def get_feedback_payload(user):
    """
    `{liked_ids, disliked_ids, skipped_ids}` for the stateless recommender,
    most recent first, each list capped at FEEDBACK_CAP. None when the
    member hasn't swiped yet (so we don't send an empty object).
    """
    if user is None or not getattr(user, 'pk', None):
        return None

    payload = {'liked_ids': [], 'disliked_ids': [], 'skipped_ids': []}
    key = {LIKE: 'liked_ids', DISLIKE: 'disliked_ids', SKIP: 'skipped_ids'}

    rows = (
        BeerSwipe.objects.filter(user=user)
        .order_by('-updated_at')
        .values_list('product_id', 'verdict')
    )
    found = False
    for product_id, verdict in rows.iterator():
        found = True
        bucket = key.get(verdict)
        if bucket and len(payload[bucket]) < FEEDBACK_CAP:
            payload[bucket].append(str(product_id))

    return payload if found else None
