"""
Bierhoppen public guest funnel API — anonymous swipe deck, a recommended
pack within a euro budget, and claiming a session's swipes on signup.

Every response is a JSON 200 with a body (the mobile apiFetch always calls
response.json(), so a 204/empty body would throw there) — except
`guest/claim/`, which uses real REST status codes (404/409) since it is an
authenticated, idempotent action rather than a public read/write.
"""

import logging

from django.db import transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from analytics.tracker import track

from .models_guest import GuestSession
from .models_swipe import SwipeSettings
from .services import RecommendationAPIError, RecommendationService
from .services_guest import (
    MIN_SWIPES_FOR_PACK,
    DeckLimitReached,
    claim_guest_session,
    extend_guest_session,
    guest_feedback_payload,
    record_guest_swipe,
    start_guest_session,
)
from .services_swipe import VALID_VERDICTS, CatalogUnavailable, recompute_taste_profile
# Same storefront base as the member swipe feature / favorites / app-shop.
from .views import SHOP_BASE_URL
from .views_swipe import _card, _cart_url

logger = logging.getLogger(__name__)

# attributes[source] tags the resulting Shopify order as originating from the
# PUBLIC web funnel — distinct from the in-app member funnel's
# 'app-bierhoppen' so the two can be told apart in Shopify order attribution.
GUEST_CART_SOURCE = 'web-bierhoppen'

MIN_PACK_COUNT, MAX_PACK_COUNT = 1, 10
MIN_PACK_BUDGET, MAX_PACK_BUDGET = 5, 250

VALID_LOCK_ROLES = {'safe', 'adjacent', 'wildcard'}
MAX_EXCLUDE = 200


def _safe_float(value):
    """float(value), tolerant of None/blank/unparseable input (a future
    recommender change must never crash the app over a malformed number)."""
    if value in (None, ''):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_locked(raw, count):
    """
    Validate the guest pack editor's `locked` list:
    `[{product_id, role}]`, role in VALID_LOCK_ROLES, length <= count.

    Returns the parsed list, or None if `raw` is invalid shape/role/length
    (the caller returns a 400 `invalid_locked`).
    """
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > count:
        return None
    parsed = []
    for item in raw:
        if not isinstance(item, dict):
            return None
        product_id = str(item.get('product_id') or '').strip()
        role = str(item.get('role') or '').strip()
        if not product_id or role not in VALID_LOCK_ROLES:
            return None
        parsed.append({'product_id': product_id, 'role': role})
    return parsed


def _parse_exclude(raw):
    """Validate the guest pack editor's `exclude` list of product-id
    strings, length <= MAX_EXCLUDE. Returns the parsed list, or None if
    invalid (the caller returns a 400 `invalid_exclude`)."""
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_EXCLUDE:
        return None
    parsed = []
    for item in raw:
        product_id = str(item or '').strip()
        if not product_id:
            return None
        parsed.append(product_id)
    return parsed


def _guest_card(product) -> dict:
    """The swipe card for a guest: same shape as the member card, but tagged
    with the guest source (`GUEST_CART_SOURCE`) rather than the member
    funnel's, so a resulting order is attributed to the public web funnel —
    never a favorite (there is no account yet). PO decision 2026-12-15
    (reversed from the original design, which nulled cart_url here)."""
    card = _card(product, favorite_variants=set())
    card['cart_url'] = _cart_url(card['variant_id'], source=GUEST_CART_SOURCE)
    card['is_favorite'] = False
    return card


class GuestStartThrottle(ScopedRateThrottle):
    scope = 'guest_start'


class GuestSwipeThrottle(ScopedRateThrottle):
    scope = 'guest_swipe'


class GuestPackThrottle(ScopedRateThrottle):
    scope = 'guest_pack'


class GuestMoreThrottle(ScopedRateThrottle):
    scope = 'guest_more'


class GuestClaimThrottle(ScopedRateThrottle):
    scope = 'guest_claim'


class GuestCartOpenThrottle(ScopedRateThrottle):
    scope = 'guest_cart'


class GuestStartView(APIView):
    """Mint one anonymous guest session with a fresh one-time deck."""

    permission_classes = [AllowAny]
    throttle_classes = [GuestStartThrottle]

    def post(self, request):
        cfg = SwipeSettings.load()
        if not cfg.guest_enabled:
            return Response({'enabled': False})

        campaign_code = str(request.data.get('campaign') or '').strip()[:64]

        try:
            session, products = start_guest_session(cfg, campaign_code)
        except CatalogUnavailable:
            # Catalog cache is cold/empty — same quiet response as the kill
            # switch; nothing is persisted, so the next request tries again.
            return Response({'enabled': False})

        cards = [_guest_card(product) for product in products]

        track('bierhoppen_guest_start', user=None,
              campaign=campaign_code or None, deck_size=len(cards))

        return Response({
            # Same idiom as the member SwipeDeckView: the success body carries
            # an explicit enabled flag, because the mobile narrowing helper
            # (isGuestDeckEnabled) checks `enabled === true` — without it every
            # SUCCESSFUL start rendered as "Bierhoppen is er even niet"
            # (found live 2026-12-15, first incognito visitor).
            'enabled': True,
            'token': session.token,
            'deck_size': len(cards),
            'cards': cards,
        })


class GuestSwipeView(APIView):
    """Record one verdict for a card in a guest session's deck."""

    permission_classes = [AllowAny]
    throttle_classes = [GuestSwipeThrottle]

    def post(self, request):
        cfg = SwipeSettings.load()
        if not cfg.guest_enabled:
            return Response({'enabled': False})

        token = str(request.data.get('token') or '').strip()
        product_id = str(request.data.get('product_id') or '').strip()
        verdict = str(request.data.get('verdict') or '').strip().lower()

        if not token:
            return Response(
                {'error': 'token is required'}, status=status.HTTP_400_BAD_REQUEST
            )
        if not product_id:
            return Response(
                {'error': 'product_id is required'}, status=status.HTTP_400_BAD_REQUEST
            )
        if verdict not in VALID_VERDICTS:
            return Response(
                {'error': f"verdict must be one of {sorted(VALID_VERDICTS)}"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        session = GuestSession.objects.filter(token=token).first()
        if session is None:
            return Response(
                {'error': 'unknown_token'}, status=status.HTTP_400_BAD_REQUEST
            )
        if session.claimed_by_id:
            return Response(
                {'error': 'session_claimed'}, status=status.HTTP_400_BAD_REQUEST
            )

        try:
            remaining, completed = record_guest_swipe(session, product_id, verdict)
        except ValueError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response({
            'recorded': True,
            'remaining': remaining,
            'completed': completed,
        })


class GuestMoreView(APIView):
    """Deal another batch of NEW cards onto a guest session's deck — the
    "deal me more" escape hatch for a guest who runs out of cards."""

    permission_classes = [AllowAny]
    throttle_classes = [GuestMoreThrottle]

    def post(self, request):
        cfg = SwipeSettings.load()
        if not cfg.guest_enabled:
            return Response({'enabled': False})

        token = str(request.data.get('token') or '').strip()
        if not token:
            return Response(
                {'error': 'token is required'}, status=status.HTTP_400_BAD_REQUEST
            )

        session = GuestSession.objects.filter(token=token).first()
        if session is None:
            return Response(
                {'error': 'unknown_token'}, status=status.HTTP_400_BAD_REQUEST
            )
        if session.claimed_by_id:
            return Response(
                {'error': 'session_claimed'}, status=status.HTTP_400_BAD_REQUEST
            )

        try:
            new_products = extend_guest_session(session, cfg)
        except DeckLimitReached:
            return Response(
                {'error': 'deck_limit'}, status=status.HTTP_400_BAD_REQUEST
            )
        except CatalogUnavailable:
            # Same quiet response as start/swipe/pack: the catalog itself is
            # unavailable, not just this session's candidate pool.
            return Response({'enabled': False})

        cards = [_guest_card(product) for product in new_products]
        deck_size = len(session.deck_items or [])

        track('bierhoppen_guest_more', user=None, new_total=deck_size)

        return Response({
            'enabled': True,
            'cards': cards,
            'deck_size': deck_size,
        })


class GuestPackView(APIView):
    """Recommend a pack of 1-10 beers within a euro budget via the recommender."""

    permission_classes = [AllowAny]
    throttle_classes = [GuestPackThrottle]

    def post(self, request):
        cfg = SwipeSettings.load()
        if not cfg.guest_enabled:
            return Response({'enabled': False})

        token = str(request.data.get('token') or '').strip()
        if not token:
            return Response(
                {'error': 'token is required'}, status=status.HTTP_400_BAD_REQUEST
            )

        session = GuestSession.objects.filter(token=token).first()
        if session is None:
            return Response(
                {'error': 'unknown_token'}, status=status.HTTP_400_BAD_REQUEST
            )

        try:
            count = int(request.data.get('count'))
        except (TypeError, ValueError):
            return Response(
                {'error': f'count must be an integer between {MIN_PACK_COUNT} and {MAX_PACK_COUNT}'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not (MIN_PACK_COUNT <= count <= MAX_PACK_COUNT):
            return Response(
                {'error': f'count must be between {MIN_PACK_COUNT} and {MAX_PACK_COUNT}'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            budget = float(request.data.get('budget'))
        except (TypeError, ValueError):
            return Response(
                {'error': f'budget must be a number between {MIN_PACK_BUDGET} and {MAX_PACK_BUDGET}'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not (MIN_PACK_BUDGET <= budget <= MAX_PACK_BUDGET):
            return Response(
                {'error': f'budget must be between {MIN_PACK_BUDGET} and {MAX_PACK_BUDGET}'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if session.swipes.count() < MIN_SWIPES_FOR_PACK:
            return Response(
                {'error': 'not_enough_swipes'}, status=status.HTTP_400_BAD_REQUEST
            )

        locked = _parse_locked(request.data.get('locked'), count)
        if locked is None:
            return Response(
                {'error': 'invalid_locked'}, status=status.HTTP_400_BAD_REQUEST
            )
        exclude = _parse_exclude(request.data.get('exclude'))
        if exclude is None:
            return Response(
                {'error': 'invalid_exclude'}, status=status.HTTP_400_BAD_REQUEST
            )
        if locked and exclude:
            exclude_set = set(exclude)
            if any(item['product_id'] in exclude_set for item in locked):
                return Response(
                    {'error': 'invalid_locked'}, status=status.HTTP_400_BAD_REQUEST
                )

        feedback = guest_feedback_payload(session)
        service = RecommendationService()
        try:
            result = service.get_guest_pack(
                count=count, budget=budget, feedback=feedback,
                locked=locked, exclude=exclude,
            )
        except RecommendationAPIError as exc:
            if exc.status_code == 422:
                return Response(
                    {'error': 'not_enough_beers'}, status=status.HTTP_400_BAD_REQUEST
                )
            if exc.status_code == 400:
                return Response(
                    {'error': 'invalid_request'}, status=status.HTTP_400_BAD_REQUEST
                )
            logger.error(f"Guest pack recommender call failed: {exc}")
            return Response(
                {'error': 'recommender_unavailable'},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        except Exception as exc:  # pragma: no cover - defensive, transport failure
            logger.error(f"Unexpected guest pack error: {exc}")
            return Response(
                {'error': 'recommender_unavailable'},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        beers = []
        variant_ids = []
        for slot in result.get('slots') or []:
            beer = slot.get('beer') or {}
            variant_id = str(beer.get('variant_id') or '')
            beers.append({
                'product_id': str(beer.get('shopify_id') or ''),
                'variant_id': variant_id,
                'title': beer.get('title') or '',
                'vendor': beer.get('vendor') or '',
                'style': beer.get('style') or '',
                'price': beer.get('price'),
                'image_url': beer.get('image_url') or '',
                'untappd_rating': _safe_float(beer.get('untappd_rating')),
                'abv': _safe_float(beer.get('abv')),
                'role': slot.get('role'),
            })
            if variant_id:
                variant_ids.append(variant_id)

        cart_url = None
        if variant_ids:
            cart_path = ','.join(f"{variant_id}:1" for variant_id in variant_ids)
            cart_url = f"{SHOP_BASE_URL}/cart/{cart_path}?attributes[source]={GUEST_CART_SOURCE}"

        # Stamped once — a pack re-request (editing locked/excluded slots)
        # must not move the funnel's "first pack built" timestamp.
        if session.pack_built_at is None:
            session.pack_built_at = timezone.now()
            session.save(update_fields=['pack_built_at'])

        track('bierhoppen_guest_pack', user=None, count=count, budget=budget,
              within_budget=result.get('within_budget'),
              product_ids=[beer['product_id'] for beer in beers],
              # An edit/swap (locked or excluded slots carried on the
              # request) is a different signal than an initial pack build.
              edit=bool(locked or exclude))

        pack_value = result.get('pack_value')

        return Response({
            'beers': beers,
            # The recommender's SixpackResultSerializer declares pack_value
            # as a DRF DecimalField, which serializes to a JSON STRING
            # ("26.79") — the mobile app calls .toFixed() on it, which
            # crashes on a string. Coerce to a real number here.
            'pack_value': float(pack_value) if pack_value is not None else None,
            'within_budget': result.get('within_budget'),
            'budget': budget,
            'cart_url': cart_url,
        })


class GuestCartOpenView(APIView):
    """
    Best-effort signal that a guest tapped their pack's cart link — the
    mobile app calls this fire-and-forget right before opening `cart_url`,
    so it must never block or error loudly on a stale/unknown token.

    FROZEN for mobile (already calls this best-effort): `{token}` -> 200
    `{recorded: true}`. Claimed sessions are ALLOWED (a claimed guest can
    still open the cart) — unlike swipe/more/pack, there is no
    `session_claimed` rejection here.
    """

    permission_classes = [AllowAny]
    throttle_classes = [GuestCartOpenThrottle]

    def post(self, request):
        cfg = SwipeSettings.load()
        if not cfg.guest_enabled:
            return Response({'enabled': False})

        token = str(request.data.get('token') or '').strip()
        if not token:
            return Response(
                {'error': 'token is required'}, status=status.HTTP_400_BAD_REQUEST
            )

        session = GuestSession.objects.filter(token=token).first()
        if session is None:
            return Response(
                {'error': 'unknown_token'}, status=status.HTTP_400_BAD_REQUEST
            )

        if session.cart_opened_at is None:
            session.cart_opened_at = timezone.now()
            session.save(update_fields=['cart_opened_at'])

        track('bierhoppen_guest_cart', user=None)

        return Response({'recorded': True})


class GuestClaimView(APIView):
    """Claim a guest session's swipes into the signed-up member's account."""

    permission_classes = [IsAuthenticated]
    throttle_classes = [GuestClaimThrottle]

    def post(self, request):
        token = str(request.data.get('token') or '').strip()
        if not token:
            return Response(
                {'error': 'token is required'}, status=status.HTTP_400_BAD_REQUEST
            )

        session = GuestSession.objects.filter(token=token).first()
        if session is None:
            return Response(
                {'error': 'unknown_token'}, status=status.HTTP_404_NOT_FOUND
            )

        if session.claimed_by_id == request.user.id:
            # Idempotent re-claim by the same user: nothing new to import.
            return Response({'claimed': True, 'swipes_imported': 0})

        if session.claimed_by_id:
            return Response(
                {'error': 'already_claimed'}, status=status.HTTP_409_CONFLICT
            )

        with transaction.atomic():
            imported = claim_guest_session(request.user, session)
            session.claimed_by = request.user
            session.claimed_at = timezone.now()
            session.save(update_fields=['claimed_by', 'claimed_at'])

        recompute_taste_profile(request.user)
        track('bierhoppen_guest_claim', user=request.user, swipes_imported=imported)

        return Response({'claimed': True, 'swipes_imported': imported})
