"""
Tests for the Bierhoppen PUBLIC guest funnel (recommendations/views_guest.py).

Same idioms as test_swipe.py: the rich product cache is primed directly
(never a live Shopify call) and the recommender HTTP call is always mocked.
"""

from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from recommendations.models_guest import GuestSession, GuestSwipe
from recommendations.models_swipe import (BeerSwipe, DeckBoost, SwipeSettings,
                                          UserTasteProfile)
from recommendations.services import RecommendationAPIError, RecommendationService
from recommendations.services_guest import EXTEND_BATCH, MAX_GUEST_DECK, MIN_SWIPES_FOR_PACK
from recommendations.test_swipe import make_product, prime_cache

User = get_user_model()


@override_settings(CACHES={'default': {
    'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}})
class GuestTestBase(TestCase):

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.products = [make_product(i) for i in range(40)]
        prime_cache(self.products)

    def tearDown(self):
        cache.clear()

    def _make_session(self, product_ids=None, claimed_by=None, token=None):
        """Create a GuestSession directly (bypassing /guest/start/) so swipe
        and pack tests don't depend on deck composition."""
        product_ids = product_ids or [str(1000 + i) for i in range(20)]
        deck_items = [
            {'product_id': pid, 'position': i} for i, pid in enumerate(product_ids)
        ]
        return GuestSession.objects.create(
            token=token or ('test-token-' + ('claimed' if claimed_by else 'open')),
            deck_items=deck_items,
            claimed_by=claimed_by,
            claimed_at=timezone.now() if claimed_by else None,
        )

    def _seed_swipes(self, session, count=10, verdict=BeerSwipe.VERDICT_LIKE):
        GuestSwipe.objects.bulk_create([
            GuestSwipe(session=session, product_id=f"g{i}", verdict=verdict)
            for i in range(count)
        ])


class GuestStartTests(GuestTestBase):

    def test_start_mints_session_and_filtered_deck(self):
        response = self.client.post('/api/recommendations/guest/start/', {}, format='json')
        self.assertEqual(response.status_code, 200)
        body = response.json()
        # The mobile isGuestDeckEnabled narrowing requires an explicit flag
        # on SUCCESS too — a missing field rendered as "feature off" live.
        self.assertIs(body['enabled'], True)
        self.assertTrue(body['token'])
        cfg = SwipeSettings.load()
        self.assertEqual(body['deck_size'], cfg.guest_deck_size)
        self.assertEqual(len(body['cards']), cfg.guest_deck_size)

        session = GuestSession.objects.get(token=body['token'])
        self.assertEqual(len(session.deck_items), cfg.guest_deck_size)
        self.assertIsNone(session.claimed_by)

    def test_card_shape_has_web_source_cart_url_and_no_favorite(self):
        """PO decision reversed 2026-12-15: guest cards now carry an
        additive cart link too, tagged with the web (guest) source rather
        than the member funnel's — never a favorite (no account yet)."""
        response = self.client.post('/api/recommendations/guest/start/', {}, format='json')
        card = response.json()['cards'][0]
        for key in ('product_id', 'variant_id', 'title', 'vendor', 'style', 'abv',
                    'untappd_rating', 'price', 'image_url', 'image_urls',
                    'product_url', 'cart_url', 'is_favorite'):
            self.assertIn(key, card)
        self.assertTrue(card['cart_url'].startswith('https://houseofbeers.nl/cart/add?id='))
        self.assertIn(f"id={card['variant_id']}", card['cart_url'])
        self.assertTrue(card['cart_url'].endswith('attributes[source]=web-bierhoppen'))
        self.assertFalse(card['is_favorite'])

    def test_image_less_product_excluded_from_guest_deck(self):
        products = [make_product(i) for i in range(5)]
        products[0]['image_url'] = ''
        prime_cache(products)
        cfg = SwipeSettings.load()
        cfg.guest_deck_size = 5
        cfg.save()

        response = self.client.post('/api/recommendations/guest/start/', {}, format='json')
        ids = {card['product_id'] for card in response.json()['cards']}
        self.assertNotIn('1000', ids)

    def test_glazen_style_excluded_from_guest_deck(self):
        """Glasses (soort_bier 'Glazen') must never reach a guest deck —
        same live finding as the member pool, separate code path."""
        products = [make_product(i) for i in range(5)]
        products[0]['style'] = 'Glazen'
        prime_cache(products)
        cfg = SwipeSettings.load()
        cfg.guest_deck_size = 5
        cfg.save()

        response = self.client.post('/api/recommendations/guest/start/', {}, format='json')
        ids = {card['product_id'] for card in response.json()['cards']}
        self.assertNotIn('1000', ids)

    def test_merch_tag_excluded_from_guest_deck(self):
        """Excluded tags (e.g. app-only) are kept out, same as the member deck."""
        products = [make_product(i) for i in range(5)]
        products[0]['tags'] = ['app-only']
        prime_cache(products)
        cfg = SwipeSettings.load()
        cfg.guest_deck_size = 5
        cfg.save()

        response = self.client.post('/api/recommendations/guest/start/', {}, format='json')
        ids = {card['product_id'] for card in response.json()['cards']}
        self.assertNotIn('1000', ids)

    def test_guest_disabled_returns_disabled_without_persisting(self):
        cfg = SwipeSettings.load()
        cfg.guest_enabled = False
        cfg.save()

        response = self.client.post('/api/recommendations/guest/start/', {}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'enabled': False})
        self.assertFalse(GuestSession.objects.exists())

    def test_member_feature_disabled_does_not_affect_guest_funnel(self):
        """`enabled` (member kill switch) and `guest_enabled` are independent."""
        cfg = SwipeSettings.load()
        cfg.enabled = False
        cfg.save()

        response = self.client.post('/api/recommendations/guest/start/', {}, format='json')
        self.assertTrue(response.json().get('token'))

    def test_empty_catalog_returns_disabled_and_persists_nothing(self):
        cache.clear()
        with patch('users.services.shopify.ShopifyService') as MockService:
            MockService.return_value.get_active_products_rich.return_value = []
            response = self.client.post('/api/recommendations/guest/start/', {}, format='json')
        self.assertEqual(response.json(), {'enabled': False})
        self.assertFalse(GuestSession.objects.exists())

    def test_campaign_code_is_stored(self):
        response = self.client.post(
            '/api/recommendations/guest/start/', {'campaign': 'insta-promo'}, format='json'
        )
        token = response.json()['token']
        session = GuestSession.objects.get(token=token)
        self.assertEqual(session.campaign_code, 'insta-promo')

    def test_analytics_event_fired_with_no_user(self):
        from analytics.models import UsageEvent

        self.client.post('/api/recommendations/guest/start/', {}, format='json')
        event = UsageEvent.objects.get(event_type='bierhoppen_guest_start')
        self.assertIsNone(event.user)


class GuestDeckBoostTests(GuestTestBase):
    """
    DeckBoost also guarantees a slot in the public guest deck — gated by
    its own `applies_to_guests` flag. Mirrors DeckBoostTests in
    test_swipe.py.

    With 40 fixture products over 10 styles and the default
    `guest_deck_size` (20), cold start's style round-robin deals exactly
    the best TWO (by id) per style — ranks 0 and 1 — to fill 20 slots.
    Product `1039` is rank 3 in its style bucket (indices 9/19/29/39 share
    a style) and is never dealt without a boost; it's used as the "not
    normally picked" target below.
    """

    def _make_boost(self, product_id, **kwargs):
        today = timezone.localdate()
        kwargs.setdefault('active', True)
        kwargs.setdefault('start_date', today - timedelta(days=1))
        kwargs.setdefault('end_date', today + timedelta(days=1))
        return DeckBoost.objects.create(product_id=str(product_id), **kwargs)

    def test_boost_applying_to_guests_gets_a_guaranteed_slot(self):
        self._make_boost('1039', applies_to_guests=True)

        response = self.client.post('/api/recommendations/guest/start/', {}, format='json')
        body = response.json()
        ids = [card['product_id'] for card in body['cards']]
        self.assertIn('1039', ids)
        self.assertEqual(len(ids), 20)

        session = GuestSession.objects.get(token=body['token'])
        item = next(i for i in session.deck_items if i['product_id'] == '1039')
        self.assertTrue(item.get('boosted'))
        others = [i for i in session.deck_items if i['product_id'] != '1039']
        self.assertTrue(all(not i.get('boosted') for i in others))

    def test_boost_not_applying_to_guests_is_skipped(self):
        self._make_boost('1039', applies_to_guests=False)

        response = self.client.post('/api/recommendations/guest/start/', {}, format='json')
        ids = {card['product_id'] for card in response.json()['cards']}
        self.assertNotIn('1039', ids)

    def test_boosted_guest_swipe_is_flagged(self):
        self._make_boost('1039', applies_to_guests=True)

        response = self.client.post('/api/recommendations/guest/start/', {}, format='json')
        token = response.json()['token']
        normal_id = next(
            card['product_id'] for card in response.json()['cards']
            if card['product_id'] != '1039'
        )

        self.client.post('/api/recommendations/guest/swipe/', {
            'token': token, 'product_id': '1039', 'verdict': 'like',
        }, format='json')
        self.client.post('/api/recommendations/guest/swipe/', {
            'token': token, 'product_id': normal_id, 'verdict': 'like',
        }, format='json')

        session = GuestSession.objects.get(token=token)
        self.assertTrue(
            GuestSwipe.objects.get(session=session, product_id='1039').boosted
        )
        self.assertFalse(
            GuestSwipe.objects.get(session=session, product_id=normal_id).boosted
        )


class GuestSwipeTests(GuestTestBase):

    def setUp(self):
        super().setUp()
        self.session = self._make_session()
        self.deck_ids = self.session.product_ids

    def test_swipe_records_and_decrements_remaining(self):
        response = self.client.post('/api/recommendations/guest/swipe/', {
            'token': self.session.token, 'product_id': self.deck_ids[0], 'verdict': 'like',
        }, format='json')
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body['recorded'])
        self.assertEqual(body['remaining'], len(self.deck_ids) - 1)
        self.assertFalse(body['completed'])

        swipe = GuestSwipe.objects.get(session=self.session, product_id=self.deck_ids[0])
        self.assertEqual(swipe.verdict, 'like')
        product = next(p for p in self.products if str(p['id']) == self.deck_ids[0])
        self.assertEqual(swipe.title, product['title'])
        self.assertEqual(swipe.price, Decimal('4.50'))

    def test_reswipe_updates_without_duplicate_row(self):
        for verdict in ('like', 'dislike', 'dislike'):
            self.client.post('/api/recommendations/guest/swipe/', {
                'token': self.session.token, 'product_id': self.deck_ids[0], 'verdict': verdict,
            }, format='json')
        self.assertEqual(GuestSwipe.objects.filter(session=self.session).count(), 1)
        self.assertEqual(
            GuestSwipe.objects.get(session=self.session, product_id=self.deck_ids[0]).verdict,
            'dislike',
        )

    def test_product_outside_deck_is_rejected(self):
        outsider = next(
            str(p['id']) for p in self.products if str(p['id']) not in self.deck_ids
        )
        response = self.client.post('/api/recommendations/guest/swipe/', {
            'token': self.session.token, 'product_id': outsider, 'verdict': 'like',
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('error', response.json())
        self.assertFalse(GuestSwipe.objects.exists())

    def test_bad_verdict_rejected(self):
        response = self.client.post('/api/recommendations/guest/swipe/', {
            'token': self.session.token, 'product_id': self.deck_ids[0], 'verdict': 'love',
        }, format='json')
        self.assertEqual(response.status_code, 400)

    def test_unknown_token_rejected(self):
        response = self.client.post('/api/recommendations/guest/swipe/', {
            'token': 'does-not-exist', 'product_id': self.deck_ids[0], 'verdict': 'like',
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('error', response.json())

    def test_claimed_session_rejects_further_swipes(self):
        user = User.objects.create_user(email='claimer@example.com', password='pw12345!',
                                         username='claimer@example.com')
        self.session.claimed_by = user
        self.session.claimed_at = timezone.now()
        self.session.save()

        response = self.client.post('/api/recommendations/guest/swipe/', {
            'token': self.session.token, 'product_id': self.deck_ids[0], 'verdict': 'like',
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error'], 'session_claimed')

    def test_guest_disabled_short_circuits_swipe(self):
        cfg = SwipeSettings.load()
        cfg.guest_enabled = False
        cfg.save()
        response = self.client.post('/api/recommendations/guest/swipe/', {
            'token': self.session.token, 'product_id': self.deck_ids[0], 'verdict': 'like',
        }, format='json')
        self.assertEqual(response.json(), {'enabled': False})

    def test_completion_flag_on_last_card(self):
        for index, product_id in enumerate(self.deck_ids):
            response = self.client.post('/api/recommendations/guest/swipe/', {
                'token': self.session.token, 'product_id': product_id, 'verdict': 'skip',
            }, format='json')
            expected = index == len(self.deck_ids) - 1
            self.assertEqual(response.json()['completed'], expected)


class GuestMoreTests(GuestTestBase):
    """POST /api/recommendations/guest/more/ — deal another batch of cards."""

    def setUp(self):
        super().setUp()
        # First 20 of the 40 primed products are the starting deck; the
        # other 20 (1020-1039) are free candidates for extension batches.
        self.session = self._make_session()

    def test_more_deals_batch_of_new_cards_no_overlap_and_grows_deck(self):
        before_ids = set(self.session.product_ids)

        response = self.client.post('/api/recommendations/guest/more/', {
            'token': self.session.token,
        }, format='json')
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertIs(body['enabled'], True)
        self.assertEqual(len(body['cards']), EXTEND_BATCH)

        new_ids = {card['product_id'] for card in body['cards']}
        self.assertEqual(new_ids & before_ids, set())

        self.session.refresh_from_db()
        self.assertEqual(len(self.session.deck_items), 20 + EXTEND_BATCH)
        self.assertEqual(body['deck_size'], len(self.session.deck_items))

        # Positions continue from where the original deck left off.
        positions = sorted(item['position'] for item in self.session.deck_items)
        self.assertEqual(positions, list(range(20 + EXTEND_BATCH)))

    def test_second_call_deals_different_cards_again(self):
        first = self.client.post('/api/recommendations/guest/more/', {
            'token': self.session.token,
        }, format='json')
        first_ids = {card['product_id'] for card in first.json()['cards']}

        second = self.client.post('/api/recommendations/guest/more/', {
            'token': self.session.token,
        }, format='json')
        second_ids = {card['product_id'] for card in second.json()['cards']}

        self.assertEqual(first_ids & second_ids, set())
        self.session.refresh_from_db()
        self.assertEqual(len(self.session.deck_items), 20 + 2 * EXTEND_BATCH)

    def test_deck_at_cap_rejected(self):
        session = self._make_session(
            product_ids=[f'cap{i}' for i in range(MAX_GUEST_DECK)],
            token='test-token-at-cap',
        )
        response = self.client.post('/api/recommendations/guest/more/', {
            'token': session.token,
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error'], 'deck_limit')

    def test_unknown_token_rejected(self):
        response = self.client.post('/api/recommendations/guest/more/', {
            'token': 'does-not-exist',
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error'], 'unknown_token')

    def test_claimed_session_rejected(self):
        user = User.objects.create_user(
            email='claimer-more@example.com', password='pw12345!',
            username='claimer-more@example.com',
        )
        self.session.claimed_by = user
        self.session.claimed_at = timezone.now()
        self.session.save()

        response = self.client.post('/api/recommendations/guest/more/', {
            'token': self.session.token,
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error'], 'session_claimed')

    def test_guest_disabled_short_circuits_more(self):
        cfg = SwipeSettings.load()
        cfg.guest_enabled = False
        cfg.save()
        response = self.client.post('/api/recommendations/guest/more/', {
            'token': self.session.token,
        }, format='json')
        self.assertEqual(response.json(), {'enabled': False})

    def test_empty_catalog_returns_disabled(self):
        cache.clear()
        with patch('users.services.shopify.ShopifyService') as MockService:
            MockService.return_value.get_active_products_rich.return_value = []
            response = self.client.post('/api/recommendations/guest/more/', {
                'token': self.session.token,
            }, format='json')
        self.assertEqual(response.json(), {'enabled': False})

    def test_analytics_event_fired_with_no_user(self):
        from analytics.models import UsageEvent

        self.client.post('/api/recommendations/guest/more/', {
            'token': self.session.token,
        }, format='json')
        event = UsageEvent.objects.get(event_type='bierhoppen_guest_more')
        self.assertIsNone(event.user)

    def test_scored_path_respects_price_ceiling_with_cheap_likes(self):
        """With >=5 GuestSwipes the batch is a scored assembly; cheap likes
        don't raise the ceiling, and stretch_slots=0 means nothing above the
        configured ceiling may survive in the dealt batch."""
        cheap = [make_product(i, price='4.50', rating=3.8) for i in range(30)]
        expensive = [make_product(30 + i, price='25.00', rating=4.5) for i in range(5)]
        prime_cache(cheap + expensive)

        cfg = SwipeSettings.load()
        cfg.price_stretch_slots = 0
        cfg.save()

        # 15 of the cheap products already in the deck; the rest (15 cheap +
        # 5 expensive) are available candidates for the extension batch.
        deck_ids = [str(1000 + i) for i in range(15)]
        session = self._make_session(product_ids=deck_ids, token='test-token-scored-path')
        GuestSwipe.objects.bulk_create([
            GuestSwipe(
                session=session, product_id=deck_ids[i],
                verdict=BeerSwipe.VERDICT_LIKE, price=Decimal('4.50'), style='IPA',
            )
            for i in range(5)
        ])

        response = self.client.post('/api/recommendations/guest/more/', {
            'token': session.token,
        }, format='json')
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(len(body['cards']), EXTEND_BATCH)

        ceiling = cfg.coldstart_max_price
        for card in body['cards']:
            self.assertLessEqual(Decimal(str(card['price'])), ceiling)


class GuestPackTests(GuestTestBase):

    def setUp(self):
        super().setUp()
        self.session = self._make_session()

    def _mock_pack_response(self):
        return {
            'profile_type': 'guest',
            'slots': [
                {
                    'position': 1, 'role': 'core', 'locked': False,
                    'beer': {
                        'shopify_id': '1000', 'variant_id': '9000', 'title': 'Beer 0',
                        'vendor': 'Brouwerij 0', 'style': 'IPA', 'price': '4.50',
                        'image_url': 'https://cdn/beer-0.jpg', 'untappd_rating': 4.0,
                        'abv': 6.5,
                    },
                    'reasons': [],
                },
                {
                    'position': 2, 'role': 'core', 'locked': False,
                    'beer': {
                        'shopify_id': '1001', 'variant_id': '9001', 'title': 'Beer 1',
                        'vendor': 'Brouwerij 1', 'style': 'Stout', 'price': '5.00',
                        'image_url': 'https://cdn/beer-1.jpg', 'untappd_rating': 4.2,
                        'abv': 7.0,
                    },
                    'reasons': [],
                },
            ],
            'pack_value': 9.5,
            'budget': 20,
            'within_budget': True,
        }

    def test_not_enough_swipes_rejected(self):
        self._seed_swipes(self.session, count=MIN_SWIPES_FOR_PACK - 1)
        response = self.client.post('/api/recommendations/guest/pack/', {
            'token': self.session.token, 'count': 2, 'budget': 20,
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error'], 'not_enough_swipes')

    def test_four_swipes_rejected_as_not_enough(self):
        """PO decision 2026-12-15: the floor is 5 swipes, not 10."""
        self._seed_swipes(self.session, count=4)
        response = self.client.post('/api/recommendations/guest/pack/', {
            'token': self.session.token, 'count': 2, 'budget': 20,
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error'], 'not_enough_swipes')

    def test_five_swipes_proceeds_to_recommender(self):
        self._seed_swipes(self.session, count=5)
        with patch.object(RecommendationService, 'get_guest_pack',
                          return_value=self._mock_pack_response()) as mocked:
            response = self.client.post('/api/recommendations/guest/pack/', {
                'token': self.session.token, 'count': 2, 'budget': 20,
            }, format='json')
        self.assertEqual(response.status_code, 200)
        mocked.assert_called_once()

    def test_count_out_of_bounds_rejected(self):
        self._seed_swipes(self.session)
        for count in (0, 11):
            response = self.client.post('/api/recommendations/guest/pack/', {
                'token': self.session.token, 'count': count, 'budget': 20,
            }, format='json')
            self.assertEqual(response.status_code, 400, count)

    def test_budget_out_of_bounds_rejected(self):
        self._seed_swipes(self.session)
        for budget in (4, 251):
            response = self.client.post('/api/recommendations/guest/pack/', {
                'token': self.session.token, 'count': 3, 'budget': budget,
            }, format='json')
            self.assertEqual(response.status_code, 400, budget)

    def test_unknown_token_rejected(self):
        response = self.client.post('/api/recommendations/guest/pack/', {
            'token': 'nope', 'count': 3, 'budget': 20,
        }, format='json')
        self.assertEqual(response.status_code, 400)

    def test_successful_pack_maps_recommender_response_and_cart_url(self):
        self._seed_swipes(self.session, count=10)
        with patch.object(RecommendationService, 'get_guest_pack',
                          return_value=self._mock_pack_response()) as mocked:
            response = self.client.post('/api/recommendations/guest/pack/', {
                'token': self.session.token, 'count': 2, 'budget': 20,
            }, format='json')

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(len(body['beers']), 2)
        self.assertEqual(body['beers'][0]['product_id'], '1000')
        self.assertEqual(body['beers'][0]['variant_id'], '9000')
        self.assertEqual(body['beers'][0]['title'], 'Beer 0')
        self.assertEqual(body['pack_value'], 9.5)
        self.assertTrue(body['within_budget'])
        self.assertEqual(body['budget'], 20)

        # Additive multi-add (PO decision 2026-12-16), never the replacing
        # /cart/<a>:1,<b>:1 permalink.
        self.assertTrue(body['cart_url'].startswith('https://houseofbeers.nl/cart/add?'))
        self.assertIn('id[]=9000', body['cart_url'])
        self.assertIn('id[]=9001', body['cart_url'])
        self.assertIn('attributes[source]=web-bierhoppen', body['cart_url'])

        # Feedback payload was built from this session's swipes and attached
        kwargs = mocked.call_args.kwargs
        self.assertEqual(kwargs['count'], 2)
        self.assertEqual(kwargs['budget'], 20.0)
        self.assertEqual(len(kwargs['feedback']['liked_ids']), 10)

    def test_not_enough_beers_maps_to_400(self):
        self._seed_swipes(self.session)
        with patch.object(RecommendationService, 'get_guest_pack',
                          side_effect=RecommendationAPIError('no beers', status_code=422)):
            response = self.client.post('/api/recommendations/guest/pack/', {
                'token': self.session.token, 'count': 2, 'budget': 20,
            }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error'], 'not_enough_beers')

    def test_transport_failure_maps_to_503(self):
        self._seed_swipes(self.session)
        with patch.object(RecommendationService, 'get_guest_pack',
                          side_effect=RecommendationAPIError('timeout')):
            response = self.client.post('/api/recommendations/guest/pack/', {
                'token': self.session.token, 'count': 2, 'budget': 20,
            }, format='json')
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()['error'], 'recommender_unavailable')

    def test_guest_disabled_short_circuits_pack(self):
        cfg = SwipeSettings.load()
        cfg.guest_enabled = False
        cfg.save()
        self._seed_swipes(self.session)
        response = self.client.post('/api/recommendations/guest/pack/', {
            'token': self.session.token, 'count': 2, 'budget': 20,
        }, format='json')
        self.assertEqual(response.json(), {'enabled': False})

    def test_pack_value_arrives_as_number_even_when_recommender_sends_string(self):
        """Regression for the live black-screen crash: SixpackResultSerializer's
        DecimalField serializes pack_value as a JSON string upstream."""
        self._seed_swipes(self.session)
        mock_response = self._mock_pack_response()
        mock_response['pack_value'] = '26.79'
        with patch.object(RecommendationService, 'get_guest_pack',
                          return_value=mock_response):
            response = self.client.post('/api/recommendations/guest/pack/', {
                'token': self.session.token, 'count': 2, 'budget': 20,
            }, format='json')
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body['pack_value'], 26.79)
        self.assertIsInstance(body['pack_value'], float)

    def test_pack_value_none_stays_none(self):
        self._seed_swipes(self.session)
        mock_response = self._mock_pack_response()
        mock_response['pack_value'] = None
        with patch.object(RecommendationService, 'get_guest_pack',
                          return_value=mock_response):
            response = self.client.post('/api/recommendations/guest/pack/', {
                'token': self.session.token, 'count': 2, 'budget': 20,
            }, format='json')
        self.assertIsNone(response.json()['pack_value'])

    def test_beers_carry_role(self):
        self._seed_swipes(self.session)
        with patch.object(RecommendationService, 'get_guest_pack',
                          return_value=self._mock_pack_response()):
            response = self.client.post('/api/recommendations/guest/pack/', {
                'token': self.session.token, 'count': 2, 'budget': 20,
            }, format='json')
        body = response.json()
        self.assertEqual(body['beers'][0]['role'], 'core')
        self.assertEqual(body['beers'][1]['role'], 'core')

    def test_untappd_rating_and_abv_defensively_coerced(self):
        """A malformed upstream number must not crash the response —
        falls back to None rather than raising."""
        self._seed_swipes(self.session)
        mock_response = self._mock_pack_response()
        mock_response['slots'][0]['beer']['untappd_rating'] = 'n/a'
        mock_response['slots'][0]['beer']['abv'] = ''
        with patch.object(RecommendationService, 'get_guest_pack',
                          return_value=mock_response):
            response = self.client.post('/api/recommendations/guest/pack/', {
                'token': self.session.token, 'count': 2, 'budget': 20,
            }, format='json')
        self.assertEqual(response.status_code, 200)
        beer = response.json()['beers'][0]
        self.assertIsNone(beer['untappd_rating'])
        self.assertIsNone(beer['abv'])

    def test_locked_and_exclude_forwarded_to_service(self):
        self._seed_swipes(self.session)
        locked = [{'product_id': '1000', 'role': 'safe'}]
        exclude = ['2000', '2001']
        with patch.object(RecommendationService, 'get_guest_pack',
                          return_value=self._mock_pack_response()) as mocked:
            response = self.client.post('/api/recommendations/guest/pack/', {
                'token': self.session.token, 'count': 2, 'budget': 20,
                'locked': locked, 'exclude': exclude,
            }, format='json')
        self.assertEqual(response.status_code, 200)
        kwargs = mocked.call_args.kwargs
        self.assertEqual(kwargs['locked'], locked)
        self.assertEqual(kwargs['exclude'], exclude)

    def test_locked_excluded_overlap_rejected(self):
        self._seed_swipes(self.session)
        response = self.client.post('/api/recommendations/guest/pack/', {
            'token': self.session.token, 'count': 2, 'budget': 20,
            'locked': [{'product_id': '1000', 'role': 'safe'}],
            'exclude': ['1000'],
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error'], 'invalid_locked')

    def test_locked_longer_than_count_rejected(self):
        self._seed_swipes(self.session)
        response = self.client.post('/api/recommendations/guest/pack/', {
            'token': self.session.token, 'count': 2, 'budget': 20,
            'locked': [
                {'product_id': '1000', 'role': 'safe'},
                {'product_id': '1001', 'role': 'adjacent'},
                {'product_id': '1002', 'role': 'wildcard'},
            ],
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error'], 'invalid_locked')

    def test_locked_invalid_role_rejected(self):
        self._seed_swipes(self.session)
        response = self.client.post('/api/recommendations/guest/pack/', {
            'token': self.session.token, 'count': 2, 'budget': 20,
            'locked': [{'product_id': '1000', 'role': 'bogus'}],
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error'], 'invalid_locked')

    def test_exclude_over_max_rejected(self):
        self._seed_swipes(self.session)
        response = self.client.post('/api/recommendations/guest/pack/', {
            'token': self.session.token, 'count': 2, 'budget': 20,
            'exclude': [str(i) for i in range(201)],
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error'], 'invalid_exclude')

    def test_pack_built_at_stamped_once(self):
        self._seed_swipes(self.session, count=10)
        with patch.object(RecommendationService, 'get_guest_pack',
                          return_value=self._mock_pack_response()):
            self.client.post('/api/recommendations/guest/pack/', {
                'token': self.session.token, 'count': 2, 'budget': 20,
            }, format='json')
        self.session.refresh_from_db()
        first_stamp = self.session.pack_built_at
        self.assertIsNotNone(first_stamp)

        with patch.object(RecommendationService, 'get_guest_pack',
                          return_value=self._mock_pack_response()):
            self.client.post('/api/recommendations/guest/pack/', {
                'token': self.session.token, 'count': 2, 'budget': 20,
            }, format='json')
        self.session.refresh_from_db()
        self.assertEqual(self.session.pack_built_at, first_stamp)

    def test_track_call_carries_product_ids_and_edit_flag(self):
        from analytics.models import UsageEvent

        self._seed_swipes(self.session, count=10)
        with patch.object(RecommendationService, 'get_guest_pack',
                          return_value=self._mock_pack_response()):
            self.client.post('/api/recommendations/guest/pack/', {
                'token': self.session.token, 'count': 2, 'budget': 20,
            }, format='json')
        event = UsageEvent.objects.get(event_type='bierhoppen_guest_pack')
        self.assertEqual(sorted(event.metadata['product_ids']), ['1000', '1001'])
        self.assertFalse(event.metadata['edit'])

    def test_track_call_edit_flag_true_with_locked_or_exclude(self):
        from analytics.models import UsageEvent

        self._seed_swipes(self.session, count=10)
        with patch.object(RecommendationService, 'get_guest_pack',
                          return_value=self._mock_pack_response()):
            self.client.post('/api/recommendations/guest/pack/', {
                'token': self.session.token, 'count': 2, 'budget': 20,
                'exclude': ['2000'],
            }, format='json')
        event = UsageEvent.objects.get(event_type='bierhoppen_guest_pack')
        self.assertTrue(event.metadata['edit'])

    def test_recommender_validation_error_maps_to_invalid_request(self):
        self._seed_swipes(self.session)
        with patch.object(RecommendationService, 'get_guest_pack',
                          side_effect=RecommendationAPIError('bad request', status_code=400)):
            response = self.client.post('/api/recommendations/guest/pack/', {
                'token': self.session.token, 'count': 2, 'budget': 20,
            }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error'], 'invalid_request')


class GuestClaimTests(GuestTestBase):

    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user(
            email='newmember@example.com', password='pw12345!',
            username='newmember@example.com',
        )
        self.client.force_authenticate(self.user)
        self.session = self._make_session()

    def _add_guest_swipe(self, session, product_id, verdict='like'):
        product = next(p for p in self.products if str(p['id']) == product_id)
        return GuestSwipe.objects.create(
            session=session, product_id=product_id, verdict=verdict,
            title=product['title'], style=product['style'],
            variant_id=product['variant_id'], price=Decimal(product['price']),
        )

    def test_claim_copies_swipes_and_stamps_session(self):
        self._add_guest_swipe(self.session, self.session.product_ids[0], 'like')
        self._add_guest_swipe(self.session, self.session.product_ids[1], 'dislike')

        response = self.client.post('/api/recommendations/guest/claim/', {
            'token': self.session.token,
        }, format='json')
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body['claimed'])
        self.assertEqual(body['swipes_imported'], 2)

        self.session.refresh_from_db()
        self.assertEqual(self.session.claimed_by, self.user)
        self.assertIsNotNone(self.session.claimed_at)

        self.assertEqual(BeerSwipe.objects.filter(user=self.user).count(), 2)
        self.assertEqual(
            BeerSwipe.objects.get(
                user=self.user, product_id=self.session.product_ids[0]
            ).verdict, 'like',
        )
        # Taste profile was recomputed
        self.assertTrue(UserTasteProfile.objects.filter(user=self.user).exists())

    def test_member_owned_product_is_not_overwritten(self):
        pid = self.session.product_ids[0]
        BeerSwipe.objects.create(
            user=self.user, product_id=pid, verdict=BeerSwipe.VERDICT_DISLIKE,
            deck_date=timezone.localdate(),
        )
        self._add_guest_swipe(self.session, pid, 'like')

        response = self.client.post('/api/recommendations/guest/claim/', {
            'token': self.session.token,
        }, format='json')
        self.assertEqual(response.json()['swipes_imported'], 0)
        self.assertEqual(
            BeerSwipe.objects.get(user=self.user, product_id=pid).verdict,
            'dislike',  # the member's own row wins
        )

    def test_idempotent_reclaim_by_same_user(self):
        self._add_guest_swipe(self.session, self.session.product_ids[0], 'like')
        first = self.client.post('/api/recommendations/guest/claim/', {
            'token': self.session.token,
        }, format='json')
        self.assertEqual(first.json()['swipes_imported'], 1)

        second = self.client.post('/api/recommendations/guest/claim/', {
            'token': self.session.token,
        }, format='json')
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json(), {'claimed': True, 'swipes_imported': 0})

    def test_claimed_by_another_user_is_409(self):
        other = User.objects.create_user(email='other@example.com', password='pw12345!',
                                         username='other@example.com')
        self.session.claimed_by = other
        self.session.claimed_at = timezone.now()
        self.session.save()

        response = self.client.post('/api/recommendations/guest/claim/', {
            'token': self.session.token,
        }, format='json')
        self.assertEqual(response.status_code, 409)

    def test_unknown_token_is_404(self):
        response = self.client.post('/api/recommendations/guest/claim/', {
            'token': 'does-not-exist',
        }, format='json')
        self.assertEqual(response.status_code, 404)

    def test_requires_authentication(self):
        anonymous = APIClient()
        response = anonymous.post('/api/recommendations/guest/claim/', {
            'token': self.session.token,
        }, format='json')
        self.assertIn(response.status_code, (401, 403))


class GuestCartOpenTests(GuestTestBase):
    """POST /api/recommendations/guest/cart-open/ — the fire-and-forget
    "opened the pack's cart link" signal."""

    def setUp(self):
        super().setUp()
        self.session = self._make_session()

    def test_records_and_stamps_once(self):
        response = self.client.post('/api/recommendations/guest/cart-open/', {
            'token': self.session.token,
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'recorded': True})

        self.session.refresh_from_db()
        first_stamp = self.session.cart_opened_at
        self.assertIsNotNone(first_stamp)

        # A second open must not move the funnel's "first open" timestamp.
        self.client.post('/api/recommendations/guest/cart-open/', {
            'token': self.session.token,
        }, format='json')
        self.session.refresh_from_db()
        self.assertEqual(self.session.cart_opened_at, first_stamp)

    def test_claimed_session_is_allowed(self):
        """Unlike swipe/more/pack, a claimed guest can still open the cart."""
        user = User.objects.create_user(
            email='claimer-cart@example.com', password='pw12345!',
            username='claimer-cart@example.com',
        )
        self.session.claimed_by = user
        self.session.claimed_at = timezone.now()
        self.session.save()

        response = self.client.post('/api/recommendations/guest/cart-open/', {
            'token': self.session.token,
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'recorded': True})

    def test_unknown_token_rejected(self):
        response = self.client.post('/api/recommendations/guest/cart-open/', {
            'token': 'does-not-exist',
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error'], 'unknown_token')

    def test_guest_disabled_short_circuits(self):
        cfg = SwipeSettings.load()
        cfg.guest_enabled = False
        cfg.save()
        response = self.client.post('/api/recommendations/guest/cart-open/', {
            'token': self.session.token,
        }, format='json')
        self.assertEqual(response.json(), {'enabled': False})

    def test_analytics_event_fired_with_no_user(self):
        from analytics.models import UsageEvent

        self.client.post('/api/recommendations/guest/cart-open/', {
            'token': self.session.token,
        }, format='json')
        event = UsageEvent.objects.get(event_type='bierhoppen_guest_cart')
        self.assertIsNone(event.user)


class GuestThrottleConfigTests(TestCase):

    def test_scopes_are_configured(self):
        rates = settings.REST_FRAMEWORK.get('DEFAULT_THROTTLE_RATES', {})
        for scope in ('guest_start', 'guest_swipe', 'guest_more', 'guest_pack',
                      'guest_claim', 'guest_cart'):
            self.assertIn(scope, rates)
