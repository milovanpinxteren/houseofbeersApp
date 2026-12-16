"""
Bierhoppen API — the daily swipe deck, verdicts and the liked-beers list.

Every response is a JSON 200 with a body (the mobile apiFetch always calls
response.json(), so a 204/empty body would throw there).
"""

import logging

from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from analytics.tracker import track

from .models import Favorite
from .models_swipe import BeerSwipe, SwipeDeck, SwipeSettings
from .services_swipe import (
    LIKED_LIST_CAP,
    VALID_VERDICTS,
    CatalogUnavailable,
    deck_state,
    get_or_create_deck,
    product_style,
    products_by_id,
    record_swipe,
    unlike,
)
# Same storefront base as the favorites/app-shop cart builders.
from .views import SHOP_BASE_URL

logger = logging.getLogger(__name__)

# attributes[source] tags the resulting Shopify order as Bierhoppen-originated
CART_SOURCE = 'app-bierhoppen'


def _cart_url(variant_id, source=CART_SOURCE) -> str:
    """
    Per-beer "Bestellen" link: ADDITIVE cart add (`/cart/add?id=...`), which
    appends to whatever is already in the member's webshop cart and lands on
    the cart page. Deliberately NOT a `/cart/<variant>:<qty>` permalink —
    those REPLACE the whole cart and jump to checkout, which is wrong for a
    single-beer tap mid-deck (PO decision 2026-12-14). The bulk liked-cart
    endpoint below uses the same additive form (`_bulk_cart_url`,
    PO decision 2026-12-16) — a full-cart permalink scared people straight
    into checkout, and replacing a member's existing webshop cart was hostile.

    `source` defaults to the member funnel's tag; the guest funnel
    (`views_guest._guest_card`) passes its own `GUEST_CART_SOURCE` so the
    resulting order is attributed to the public web funnel instead.
    """
    variant_id = str(variant_id or '')
    if not variant_id:
        return None
    return (
        f"{SHOP_BASE_URL}/cart/add?id={variant_id}&quantity=1"
        f"&attributes[source]={source}"
    )


def _bulk_cart_url(variant_ids, source=CART_SOURCE) -> str:
    """
    Multi-beer "vul je winkelwagen" link (liked-cart selection, guest pack):
    ADDITIVE multi-add (`/cart/add?id[]=...&id[]=...`), one unit of each
    variant, landing on the cart page — same reasoning as `_cart_url` above,
    extended to several variants in one request. Verified live on
    houseofbeers.nl 2026-12-16: both variants are added at quantity 1 and the
    browser lands on `/cart`; `attributes[source]` still persists as a cart
    attribute (replacing any same-key value), so the nightly AttributedOrder
    scan keeps attributing these orders correctly. Deliberately NOT a
    `/cart/<a>:1,<b>:1` permalink — that REPLACES the whole cart and jumps
    straight to checkout, which scares people off and is hostile to a member
    who already has something in their webshop cart (PO decision 2026-12-16).
    """
    ids = [str(variant_id) for variant_id in variant_ids if str(variant_id or '').strip()]
    if not ids:
        return None
    id_params = '&'.join(f"id[]={variant_id}" for variant_id in ids)
    return f"{SHOP_BASE_URL}/cart/add?{id_params}&attributes[source]={source}"


def _favorite_variants(user) -> set:
    return set(
        Favorite.objects.filter(user=user)
        .exclude(variant_id='')
        .values_list('variant_id', flat=True)
    )


def _card(product, favorite_variants) -> dict:
    """The rich card the swipe screen renders."""
    variant_id = str(product.get('variant_id') or '')
    return {
        'product_id': str(product.get('id')),
        'variant_id': variant_id,
        'title': product.get('title') or '',
        'vendor': product.get('vendor') or '',
        'style': product_style(product),
        'abv': product.get('abv'),
        'untappd_rating': product.get('untappd_rating'),
        'untappd_checkins': product.get('untappd_checkins'),
        'price': product.get('price'),
        'image_url': product.get('image_url') or '',
        'image_urls': product.get('image_urls') or (
            [product.get('image_url')] if product.get('image_url') else []
        ),
        'description': product.get('description') or '',
        'description_items': product.get('description_items') or [],
        'product_url': product.get('product_url') or '',
        'country': product.get('country'),
        'volume': product.get('volume'),
        'cart_url': _cart_url(variant_id),
        'is_favorite': bool(variant_id) and variant_id in favorite_variants,
    }


def _card_from_swipe(swipe, favorite_variants) -> dict:
    """Fallback card from the stored snapshot (product no longer cached)."""
    variant_id = swipe.variant_id or ''
    return {
        'product_id': swipe.product_id,
        'variant_id': variant_id,
        'title': swipe.title,
        'vendor': swipe.vendor,
        'style': swipe.style,
        'abv': float(swipe.abv) if swipe.abv is not None else None,
        'untappd_rating': float(swipe.untappd_rating) if swipe.untappd_rating is not None else None,
        'untappd_checkins': None,
        'price': str(swipe.price) if swipe.price is not None else None,
        'image_url': swipe.image_url,
        'image_urls': [swipe.image_url] if swipe.image_url else [],
        'description': '',
        'description_items': [],
        'product_url': swipe.product_url,
        'country': None,
        'volume': None,
        'cart_url': None,  # not in the catalogue any more — not orderable
        'is_favorite': bool(variant_id) and variant_id in favorite_variants,
    }


def _serialize_gift(award, position):
    """
    The FROZEN `gift` shape (deck GET response AND the respond endpoint) —
    see loyalty.models_gifts / the Bierhoppen gift card spec. `award` may be
    None (no gift offered this deck).
    """
    if award is None:
        return None

    from loyalty.models import DeckGift, DeckGiftAward

    gift = award.gift
    claim = None
    if award.status == DeckGiftAward.STATUS_CLAIMED:
        claim = {
            'points_awarded': award.points_awarded,
            'discount_code': award.discount_code or None,
            'cart_url': award.cart_url or None,
            'expires_at': award.code_expires_at.isoformat() if award.code_expires_at else None,
        }

    return {
        'gift_id': gift.id,
        'title': gift.card_title,
        'body': gift.card_body,
        'gift_type': gift.gift_type,
        'points': gift.points if gift.gift_type == DeckGift.TYPE_POINTS else None,
        'terms_url': gift.terms_url or None,
        'position': position,
        'status': award.status,
        'claim': claim,
    }


class SwipeDeckView(APIView):
    """Today's deck: generated and persisted on the first call of the day."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        cfg = SwipeSettings.load()
        if not cfg.enabled:
            # Kill switch: the app hides every Bierhoppen entry point.
            return Response({'enabled': False})

        user = request.user
        try:
            deck = get_or_create_deck(user)
        except CatalogUnavailable:
            # Catalog cache is cold/empty (e.g. after a Shopify outage) —
            # same quiet response as the kill switch; the app already
            # renders nothing for it. The next request regenerates once the
            # cache heals, instead of being stuck with an empty deck we'd
            # otherwise have persisted for the rest of the day.
            return Response({'enabled': False})
        cached = products_by_id()
        remaining, swiped = deck_state(user, deck, cached)

        favorite_variants = _favorite_variants(user)
        cards = [
            _card(cached[product_id], favorite_variants)
            for product_id in remaining
        ]

        liked_today = []
        liked_rows = BeerSwipe.objects.filter(
            user=user, verdict=BeerSwipe.VERDICT_LIKE, deck_date=deck.date
        ).order_by('-updated_at')
        for swipe in liked_rows:
            product = cached.get(swipe.product_id)
            liked_today.append(
                _card(product, favorite_variants) if product
                else _card_from_swipe(swipe, favorite_variants)
            )

        return Response({
            'enabled': True,
            'date': deck.date.isoformat(),
            'deck_size': cfg.deck_size,
            'swiped_today': len(swiped),
            'remaining': len(remaining),
            'completed': bool(deck.completed_at),
            'cards': cards,
            'liked_today': liked_today,
            'gift': _serialize_gift(deck.gift_award, deck.gift_position),
        })


class SwipeView(APIView):
    """Record one verdict for a card in today's deck."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        product_id = str(request.data.get('product_id') or '').strip()
        verdict = str(request.data.get('verdict') or '').strip().lower()

        if not product_id:
            return Response(
                {'error': 'product_id is required'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if verdict not in VALID_VERDICTS:
            return Response(
                {'error': f"verdict must be one of {sorted(VALID_VERDICTS)}"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Read before recording so the completion event fires once, not on
        # every re-post of a card in an already-finished deck.
        today = timezone.localdate()
        was_completed = SwipeDeck.objects.filter(
            user=request.user, date=today, completed_at__isnull=False
        ).exists()

        try:
            remaining, completed, position = record_swipe(request.user, product_id, verdict)
        except ValueError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        track('bierhoppen_swipe', user=request.user,
              product_id=product_id, verdict=verdict, position=position)
        if completed and not was_completed:
            track('bierhoppen_deck_completed', user=request.user,
                  date=today.isoformat())

        return Response({
            'recorded': True,
            'remaining': remaining,
            'completed': completed,
        })


class SwipeLikedView(APIView):
    """The member's liked beers, newest first."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        cached = products_by_id()
        favorite_variants = _favorite_variants(user)

        swipes = BeerSwipe.objects.filter(
            user=user, verdict=BeerSwipe.VERDICT_LIKE
        ).order_by('-updated_at')[:LIKED_LIST_CAP]

        beers = []
        for swipe in swipes:
            product = cached.get(swipe.product_id)
            buyable = product is not None
            variant_id = (
                str(product.get('variant_id') or '') if buyable else swipe.variant_id
            )
            beers.append({
                'product_id': swipe.product_id,
                'variant_id': variant_id,
                'title': swipe.title,
                'vendor': swipe.vendor,
                'style': swipe.style,
                'price': str(swipe.price) if swipe.price is not None else None,
                'image_url': swipe.image_url,
                'product_url': swipe.product_url,
                'untappd_rating': (
                    float(swipe.untappd_rating) if swipe.untappd_rating is not None else None
                ),
                'abv': float(swipe.abv) if swipe.abv is not None else None,
                # Catalogue-only extras: null once the product is gone, the
                # snapshot deliberately doesn't carry them.
                'untappd_checkins': product.get('untappd_checkins') if buyable else None,
                'country': product.get('country') if buyable else None,
                'volume': product.get('volume') if buyable else None,
                'liked_at': swipe.updated_at.isoformat(),
                'buyable': buyable,
                'cart_url': _cart_url(variant_id) if buyable else None,
                'is_favorite': bool(variant_id) and variant_id in favorite_variants,
            })

        return Response({'count': len(beers), 'beers': beers})


class SwipeLikedCartView(APIView):
    """One additive multi-variant cart link for a selection of liked beers."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        raw_ids = request.data.get('product_ids') or []
        if not isinstance(raw_ids, list):
            return Response(
                {'error': 'product_ids must be a list'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        product_ids = [str(value) for value in raw_ids if str(value).strip()]
        if not product_ids:
            return Response(
                {'error': 'product_ids is required'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        cached = products_by_id()
        swipes = BeerSwipe.objects.filter(
            user=request.user,
            verdict=BeerSwipe.VERDICT_LIKE,
            product_id__in=product_ids,
        ).order_by('-updated_at')

        variant_ids = []
        for swipe in swipes:
            product = cached.get(swipe.product_id)
            if not product:
                continue  # not buyable any more
            variant_id = str(product.get('variant_id') or '')
            if variant_id and variant_id not in variant_ids:
                variant_ids.append(variant_id)

        if not variant_ids:
            return Response(
                {'error': 'No buyable liked beers in the selection'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        cart_url = _bulk_cart_url(variant_ids, source=CART_SOURCE)

        track('cart_link', user=request.user, item_count=len(variant_ids),
              source=CART_SOURCE)

        return Response({
            'cart_url': cart_url,
            'item_count': len(variant_ids),
        })


class SwipeLikedDetailView(APIView):
    """Unlike: the row flips to `skip` so the beer may return after cooldown."""

    permission_classes = [IsAuthenticated]

    def delete(self, request, product_id):
        swipe = unlike(request.user, product_id)
        if swipe is None:
            return Response(
                {'error': 'No like found for this product'},
                status=status.HTTP_404_NOT_FOUND,
            )
        return Response({'removed': True})


class SwipeGiftRespondView(APIView):
    """Claim or decline a Bierhoppen deck gift. MEMBER-ONLY."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        from loyalty.services.gifts import GiftMintFailed, claim_gift, decline_gift

        gift_id = request.data.get('gift_id')
        verdict = str(request.data.get('verdict') or '').strip().lower()

        if not gift_id or verdict not in ('claim', 'decline'):
            return Response(
                {'error': "gift_id and verdict ('claim'|'decline') are required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if verdict == 'claim':
            try:
                award = claim_gift(gift_id, request.user)
            except GiftMintFailed:
                return Response(
                    {'error': 'mint_failed'},
                    status=status.HTTP_502_BAD_GATEWAY,
                )
        else:
            award = decline_gift(gift_id, request.user)

        if award is None:
            return Response(
                {'error': 'No gift offer found'},
                status=status.HTTP_404_NOT_FOUND,
            )

        track('bierhoppen_gift_respond', user=request.user,
              gift_id=gift_id, verdict=verdict, status=award.status)

        deck = SwipeDeck.objects.filter(
            user=request.user, gift_award=award
        ).order_by('-date').first()
        gift_position = deck.gift_position if deck else None

        return Response({'gift': _serialize_gift(award, gift_position)})
