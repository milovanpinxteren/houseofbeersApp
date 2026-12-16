"""
Tests for Bierhoppen — the daily beer swipe deck.

The rich product cache is primed directly (never a live Shopify call) and the
recommender HTTP call is always mocked.
"""

from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from recommendations.models import Favorite
from recommendations.models_swipe import (BeerSwipe, DeckBoost, SwipeDeck,
                                          SwipeEvent, SwipeSettings,
                                          UserTasteProfile)
from recommendations import services_swipe
from recommendations.services_swipe import (RICH_PRODUCT_CACHE_KEY,
                                            CatalogUnavailable,
                                            get_feedback_payload,
                                            get_or_create_deck,
                                            record_swipe)

User = get_user_model()

STYLES = ['IPA', 'Stout', 'Saison', 'Tripel', 'Lager', 'Sour', 'Pilsner',
          'Dubbel', 'Quadrupel', 'Witbier']


def make_product(index, style=None, rating=4.0, created_days_ago=400, tags=None,
                 product_type=None, price='4.50'):
    """One rich-cache product dict."""
    style = style if style is not None else STYLES[index % len(STYLES)]
    created = timezone.now() - timedelta(days=created_days_ago)
    return {
        'id': 1000 + index,
        'title': f"Beer {index}",
        'vendor': f"Brouwerij {index % 4}",
        'product_type': product_type if product_type is not None else style,
        'style': style,
        'tags': tags if tags is not None else ['bier'],
        'price': price,
        'variant_id': str(9000 + index),
        'image_url': f"https://cdn/beer-{index}.jpg",
        'handle': f"beer-{index}",
        'product_url': f"https://houseofbeers.nl/products/beer-{index}",
        'created_at': created.isoformat(),
        'abv': 6.5,
        'untappd_rating': rating,
        'untappd_checkins': 120,
        'untappd_url': f"https://untappd.com/b/{index}",
        'country': 'Nederland',
        'volume': '33cl',
        'description': f"Een lekker biertje {index}",
        'inventory': 10,
    }


def prime_cache(products):
    cache.set(RICH_PRODUCT_CACHE_KEY, products, 300)


@override_settings(CACHES={'default': {
    'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}})
class SwipeTestBase(TestCase):

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(
            email='swiper@example.com', password='pw12345!',
            username='swiper@example.com',
        )
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.products = [make_product(i) for i in range(40)]
        prime_cache(self.products)

    def tearDown(self):
        cache.clear()


class SwipeSettingsTests(SwipeTestBase):

    def test_defaults(self):
        cfg = SwipeSettings.load()
        self.assertEqual(cfg.deck_size, 15)
        self.assertEqual(cfg.dislike_cooldown_days, 180)
        self.assertEqual(cfg.skip_cooldown_days, 14)
        self.assertTrue(cfg.enabled)
        self.assertEqual(cfg.excluded_tags, 'app-only,app-archived,presale')
        # Fees ('Fee'/'FeeFlex Fee' product_type) are excluded out of the
        # box — comparison is case-insensitive via _csv_set.
        self.assertEqual(cfg.excluded_product_types, 'fee,feeflex fee')
        self.assertEqual(cfg.coldstart_max_price, Decimal('15.00'))
        self.assertEqual(cfg.price_stretch_slots, 1)

    def test_singleton_always_pk_one(self):
        first = SwipeSettings.load()
        second = SwipeSettings.objects.create(deck_size=5)
        self.assertEqual(second.pk, 1)
        self.assertEqual(SwipeSettings.objects.count(), 1)
        first.refresh_from_db()
        self.assertEqual(first.deck_size, 5)

    def test_delete_is_a_no_op(self):
        cfg = SwipeSettings.load()
        cfg.delete()
        self.assertEqual(SwipeSettings.objects.count(), 1)

    def test_kill_switch_hides_everything(self):
        cfg = SwipeSettings.load()
        cfg.enabled = False
        cfg.save()

        response = self.client.get('/api/recommendations/swipe/deck/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'enabled': False})
        # No deck is generated while the feature is off
        self.assertFalse(SwipeDeck.objects.exists())


class DeckGenerationTests(SwipeTestBase):

    def _deck_ids(self):
        response = self.client.get('/api/recommendations/swipe/deck/')
        self.assertEqual(response.status_code, 200)
        return [card['product_id'] for card in response.json()['cards']]

    def test_deck_has_deck_size_cards(self):
        data = self.client.get('/api/recommendations/swipe/deck/').json()
        self.assertTrue(data['enabled'])
        self.assertEqual(data['deck_size'], 15)
        self.assertEqual(len(data['cards']), 15)
        self.assertEqual(data['remaining'], 15)
        self.assertEqual(data['swiped_today'], 0)
        self.assertFalse(data['completed'])
        self.assertEqual(data['liked_today'], [])
        self.assertEqual(data['date'], timezone.localdate().isoformat())

    def test_card_shape(self):
        card = self.client.get('/api/recommendations/swipe/deck/').json()['cards'][0]
        for key in ('product_id', 'variant_id', 'title', 'vendor', 'style', 'abv',
                    'untappd_rating', 'untappd_checkins', 'price', 'image_url',
                    'image_urls', 'description', 'product_url', 'country', 'volume',
                    'cart_url', 'is_favorite'):
            self.assertIn(key, card)
        # The fixture has no 'image_urls' key, so the card falls back to a
        # one-item list built from image_url.
        self.assertEqual(card['image_urls'], [card['image_url']])
        # Per-beer link is the ADDITIVE /cart/add form, never a replacing
        # /cart/<variant>:<qty> permalink (PO decision 2026-12-14).
        self.assertTrue(card['cart_url'].startswith('https://houseofbeers.nl/cart/add?id='))
        self.assertIn('&quantity=1', card['cart_url'])
        self.assertTrue(card['cart_url'].endswith('&attributes[source]=app-bierhoppen'))
        self.assertFalse(card['is_favorite'])

    def test_deck_is_stable_across_requests(self):
        first = self._deck_ids()
        second = self._deck_ids()
        self.assertEqual(first, second)
        self.assertEqual(SwipeDeck.objects.filter(user=self.user).count(), 1)

    def test_deck_is_deterministic_for_same_inputs(self):
        """Same user id + date + pool => same deck, order included."""
        today = timezone.localdate()
        deck_one = get_or_create_deck(self.user, today)
        ids_one = deck_one.product_ids

        SwipeDeck.objects.all().delete()
        deck_two = get_or_create_deck(self.user, today)
        self.assertEqual(ids_one, deck_two.product_ids)

    def test_is_favorite_flag(self):
        product = self.products[0]
        Favorite.objects.create(
            user=self.user, beer_id='x', variant_id=str(99999),
            title='Other', style='IPA',
        )
        # Favorite on an unrelated variant does not flag anything
        data = self.client.get('/api/recommendations/swipe/deck/').json()
        self.assertTrue(all(not card['is_favorite'] for card in data['cards']))
        self.assertIsNotNone(product)


class ColdStartTests(SwipeTestBase):

    def test_first_deck_covers_distinct_styles(self):
        deck = get_or_create_deck(self.user)
        styles = [
            next(p for p in self.products if str(p['id']) == pid)['style']
            for pid in deck.product_ids
        ]
        # 10 distinct styles in the fixture, 15 cards => every style once,
        # the rest are second-bests. Must be at least the 10 distinct styles.
        self.assertEqual(len(set(styles)), 10)

    def test_cold_start_prefers_highest_rated_per_style(self):
        products = [
            make_product(0, style='IPA', rating=3.0),
            make_product(1, style='IPA', rating=4.6),
            make_product(2, style='Stout', rating=3.2),
            make_product(3, style='Stout', rating=4.8),
        ]
        prime_cache(products)
        cfg = SwipeSettings.load()
        cfg.deck_size = 2
        cfg.save()

        deck = get_or_create_deck(self.user)
        self.assertEqual(set(deck.product_ids), {'1001', '1003'})


class PriceCeilingTests(SwipeTestBase):
    """price_ceiling(): cold-start floor until enough likes prove tolerance."""

    def _taste(self, count=0, p90=None):
        return {'price': {'count': count, 'p50': None, 'p90': p90}}

    def test_default_ceiling_below_minimum_liked_price_sample(self):
        cfg = SwipeSettings.load()
        taste = self._taste(count=4, p90=50.0)  # one short of the 5-sample minimum
        self.assertEqual(services_swipe.price_ceiling(taste, cfg), cfg.coldstart_max_price)

    def test_ceiling_with_no_liked_prices_at_all(self):
        cfg = SwipeSettings.load()
        taste = self._taste()
        self.assertEqual(services_swipe.price_ceiling(taste, cfg), cfg.coldstart_max_price)

    def test_ceiling_grows_to_p90_times_1_4_past_the_minimum(self):
        cfg = SwipeSettings.load()
        taste = self._taste(count=5, p90=20.0)
        self.assertEqual(
            services_swipe.price_ceiling(taste, cfg),
            Decimal('20.0') * Decimal('1.4'),
        )

    def test_ceiling_never_drops_below_the_coldstart_floor(self):
        cfg = SwipeSettings.load()
        taste = self._taste(count=10, p90=5.0)  # 5.0 * 1.4 = 7.0, below the 15.00 floor
        self.assertEqual(services_swipe.price_ceiling(taste, cfg), cfg.coldstart_max_price)


class ColdStartPriceTests(SwipeTestBase):
    """Cold-start deck: cheap-only subset, no stretch slots, cheapest-first backfill."""

    def test_nothing_above_ceiling_when_enough_cheap_supply_exists(self):
        cfg = SwipeSettings.load()
        cfg.deck_size = 5
        cfg.save()
        affordable = [make_product(i, price='4.50') for i in range(8)]
        expensive = [make_product(i, price='50.00') for i in range(8, 11)]
        prime_cache(affordable + expensive)

        deck = get_or_create_deck(self.user)
        ids = set(deck.product_ids)
        self.assertEqual(len(ids), 5)
        expensive_ids = {str(1000 + i) for i in range(8, 11)}
        self.assertEqual(ids & expensive_ids, set())

    def test_backfills_cheapest_first_when_affordable_supply_is_short(self):
        cfg = SwipeSettings.load()
        cfg.deck_size = 3
        cfg.save()
        products = [make_product(0, price='4.50')]  # only one affordable card
        for i, price in enumerate(['20.00', '19.00', '18.00', '17.00', '16.00'], start=1):
            products.append(make_product(i, price=price))
        prime_cache(products)

        deck = get_or_create_deck(self.user)
        ids = deck.product_ids
        self.assertEqual(len(ids), 3)
        self.assertIn('1000', ids)   # the only affordable card
        self.assertIn('1005', ids)   # 16.00 - cheapest stretch candidate
        self.assertIn('1004', ids)   # 17.00 - second cheapest
        self.assertNotIn('1003', ids)  # 18.00
        self.assertNotIn('1002', ids)  # 19.00
        self.assertNotIn('1001', ids)  # 20.00 - most expensive, excluded


class DeckBoostTests(SwipeTestBase):
    """
    DeckBoost — "Mart heeft een nieuw bier met goede marge" — guarantees a
    slot for a specific product while active, subject to the normal
    eligibility filters (see `services_swipe._inject_boosts`).
    """

    def _make_boost(self, product_id, start_offset=-1, end_offset=1, **kwargs):
        today = timezone.localdate()
        kwargs.setdefault('active', True)
        return DeckBoost.objects.create(
            product_id=str(product_id),
            start_date=today + timedelta(days=start_offset),
            end_date=today + timedelta(days=end_offset),
            **kwargs,
        )

    def _non_dealt_ids(self, count=1):
        """Product ids NOT selected by a boost-free cold-start deck — used
        to prove a boost actually EARNED its slot rather than just
        happening to be picked anyway."""
        baseline = get_or_create_deck(self.user).product_ids
        SwipeDeck.objects.all().delete()
        candidates = [
            str(p['id']) for p in self.products if str(p['id']) not in baseline
        ]
        self.assertGreaterEqual(len(candidates), count)
        return candidates[:count]

    def test_active_boost_gets_a_guaranteed_slot(self):
        boosted_id = self._non_dealt_ids(1)[0]
        self._make_boost(boosted_id)

        deck = get_or_create_deck(self.user)
        self.assertIn(boosted_id, deck.product_ids)
        self.assertEqual(len(deck.product_ids), 15)

        item = next(i for i in deck.items if i['product_id'] == boosted_id)
        self.assertTrue(item.get('boosted'))
        others = [i for i in deck.items if i['product_id'] != boosted_id]
        self.assertTrue(all(not i.get('boosted') for i in others))

    def test_boost_product_not_in_pool_is_silently_skipped(self):
        boosted_product = self.products[0]
        boosted_product_id = str(boosted_product['id'])
        products = list(self.products)
        # 'presale' is in the default excluded_tags list -> fails the
        # candidate pool filter, same as an already-swiped product would.
        products[0] = {**boosted_product, 'tags': ['presale']}
        prime_cache(products)
        self._make_boost(boosted_product_id)

        deck = get_or_create_deck(self.user)
        self.assertNotIn(boosted_product_id, deck.product_ids)
        self.assertEqual(len(deck.product_ids), 15)
        self.assertTrue(all(not item.get('boosted') for item in deck.items))

    def test_more_than_cap_boosts_only_two_injected(self):
        non_dealt = self._non_dealt_ids(3)
        for product_id in non_dealt:
            self._make_boost(product_id)

        deck = get_or_create_deck(self.user)
        boosted_in_deck = {
            item['product_id'] for item in deck.items if item.get('boosted')
        }
        # DeckBoost.active_for() orders oldest-first; the two boosts created
        # first (lowest id) win the two available slots.
        self.assertEqual(boosted_in_deck, set(non_dealt[:2]))
        self.assertEqual(len(deck.product_ids), 15)

    def test_boost_outside_window_is_not_injected(self):
        boosted_id = self._non_dealt_ids(1)[0]
        self._make_boost(boosted_id, start_offset=-10, end_offset=-1)  # ended yesterday

        deck = get_or_create_deck(self.user)
        self.assertNotIn(boosted_id, deck.product_ids)

    def test_inactive_boost_is_not_injected(self):
        boosted_id = self._non_dealt_ids(1)[0]
        self._make_boost(boosted_id, active=False)

        deck = get_or_create_deck(self.user)
        self.assertNotIn(boosted_id, deck.product_ids)

    def test_swiping_boosted_card_flags_beerswipe_and_event(self):
        boosted_id = self._non_dealt_ids(1)[0]
        self._make_boost(boosted_id)

        deck = get_or_create_deck(self.user)
        self.assertIn(boosted_id, deck.product_ids)
        normal_id = next(pid for pid in deck.product_ids if pid != boosted_id)

        record_swipe(self.user, boosted_id, 'like')
        record_swipe(self.user, normal_id, 'like')

        self.assertTrue(
            BeerSwipe.objects.get(user=self.user, product_id=boosted_id).boosted
        )
        self.assertFalse(
            BeerSwipe.objects.get(user=self.user, product_id=normal_id).boosted
        )
        self.assertTrue(
            SwipeEvent.objects.get(user=self.user, product_id=boosted_id).boosted
        )
        self.assertFalse(
            SwipeEvent.objects.get(user=self.user, product_id=normal_id).boosted
        )


class CatalogUnavailableTests(SwipeTestBase):
    """
    An empty rich-product CATALOG (cold cache + failed Shopify fetch) must
    never persist a SwipeDeck — that would strand the member with an empty
    deck for the rest of the day even once the catalog heals. An empty POOL
    for one member because a healthy catalog is fully excluded/swiped is a
    different, legitimate case and must still persist as before.
    """

    def _mock_empty_catalog(self):
        return patch('users.services.shopify.ShopifyService')

    def test_empty_catalog_raises_and_persists_nothing(self):
        cache.clear()  # no primed rich cache -> _get_rich_products falls through to a live fetch
        with self._mock_empty_catalog() as MockService:
            MockService.return_value.get_active_products_rich.return_value = []
            with self.assertRaises(CatalogUnavailable):
                get_or_create_deck(self.user)
        self.assertFalse(SwipeDeck.objects.filter(user=self.user).exists())

    def test_deck_view_reports_disabled_when_catalog_unavailable(self):
        cache.clear()
        with self._mock_empty_catalog() as MockService:
            MockService.return_value.get_active_products_rich.return_value = []
            response = self.client.get('/api/recommendations/swipe/deck/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'enabled': False})
        self.assertFalse(SwipeDeck.objects.filter(user=self.user).exists())

    def test_next_request_creates_a_real_deck_once_cache_heals(self):
        cache.clear()
        with self._mock_empty_catalog() as MockService:
            MockService.return_value.get_active_products_rich.return_value = []
            first = self.client.get('/api/recommendations/swipe/deck/')
        self.assertEqual(first.json(), {'enabled': False})
        self.assertFalse(SwipeDeck.objects.exists())

        prime_cache(self.products)  # cache heals
        second = self.client.get('/api/recommendations/swipe/deck/')
        self.assertTrue(second.json()['enabled'])
        self.assertEqual(len(second.json()['cards']), 15)
        self.assertTrue(SwipeDeck.objects.filter(user=self.user).exists())

    def test_record_swipe_surfaces_catalog_unavailable_as_value_error(self):
        cache.clear()
        with self._mock_empty_catalog() as MockService:
            MockService.return_value.get_active_products_rich.return_value = []
            with self.assertRaises(ValueError):
                record_swipe(self.user, '1000', 'like')
        self.assertFalse(SwipeDeck.objects.exists())

    def test_swipe_post_is_a_400_when_catalog_unavailable(self):
        cache.clear()
        with self._mock_empty_catalog() as MockService:
            MockService.return_value.get_active_products_rich.return_value = []
            response = self.client.post('/api/recommendations/swipe/', {
                'product_id': '1000', 'verdict': 'like',
            }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('error', response.json())

    def test_exhausted_pool_with_healthy_catalog_still_persists_a_deck(self):
        """Every product excluded by tag => empty POOL, non-empty CATALOG."""
        cfg = SwipeSettings.load()
        cfg.excluded_tags = 'bier'  # every fixture product carries this tag
        cfg.save()

        response = self.client.get('/api/recommendations/swipe/deck/')
        data = response.json()
        self.assertTrue(data['enabled'])
        self.assertEqual(data['cards'], [])
        self.assertTrue(
            SwipeDeck.objects.filter(user=self.user, date=timezone.localdate()).exists()
        )


class ScoredDeckTests(SwipeTestBase):
    """Past the cold-start threshold the deck is scored, not just diverse."""

    def _seed_history(self, style, verdict, count, start=500):
        today = timezone.localdate()
        BeerSwipe.objects.bulk_create([
            BeerSwipe(user=self.user, product_id=f"hist{start + i}",
                      verdict=verdict, deck_date=today, style=style)
            for i in range(count)
        ])

    def test_liked_style_dominates_the_exploit_slots(self):
        self._seed_history('IPA', BeerSwipe.VERDICT_LIKE, 6)
        self._seed_history('Stout', BeerSwipe.VERDICT_DISLIKE, 6, start=600)

        taste = services_swipe.compute_user_taste(self.user)
        self.assertEqual(taste['total_swipes'], 12)
        self.assertGreater(taste['styles']['ipa']['affinity'],
                           taste['styles']['stout']['affinity'])

        deck = get_or_create_deck(self.user)
        by_id = {str(p['id']): p for p in self.products}
        styles = [by_id[pid]['style'] for pid in deck.product_ids]
        self.assertGreater(styles.count('IPA'), styles.count('Stout'))

    def test_scored_deck_is_deterministic(self):
        self._seed_history('IPA', BeerSwipe.VERDICT_LIKE, 6)
        today = timezone.localdate()

        first = get_or_create_deck(self.user, today).product_ids
        SwipeDeck.objects.all().delete()
        second = get_or_create_deck(self.user, today).product_ids
        self.assertEqual(first, second)
        self.assertEqual(len(first), 15)

    def test_short_pool_yields_a_short_deck(self):
        self._seed_history('IPA', BeerSwipe.VERDICT_LIKE, 6)
        prime_cache(self.products[:4])
        deck = get_or_create_deck(self.user)
        self.assertEqual(len(deck.product_ids), 4)
        self.assertEqual(len(set(deck.product_ids)), 4)


class PriceFitScoringTests(SwipeTestBase):
    """price_fit decay affects _score ordering directly."""

    def _neutral_taste(self):
        return {'styles': {}, 'totals': {}, 'total_swipes': 10,
                'price': {'count': 0, 'p50': None, 'p90': None}}

    def test_expensive_low_fit_beer_scores_below_equal_affinity_cheap_one(self):
        taste = self._neutral_taste()
        ceiling = Decimal('15.00')
        cheap = make_product(0, price='4.50', rating=4.0)
        expensive = make_product(1, price='40.00', rating=4.0)  # same quality/affinity/novelty

        cheap_score = services_swipe._score(cheap, taste, ceiling)
        expensive_score = services_swipe._score(expensive, taste, ceiling)
        self.assertLess(expensive_score, cheap_score)

    def test_price_fit_is_neutral_within_the_ceiling(self):
        taste = self._neutral_taste()
        ceiling = Decimal('15.00')
        at_ceiling = make_product(0, price='15.00', rating=4.0)
        well_under = make_product(1, price='4.50', rating=4.0)
        self.assertEqual(
            services_swipe._score(at_ceiling, taste, ceiling),
            services_swipe._score(well_under, taste, ceiling),
        )

    def test_unknown_price_is_fit_neutral(self):
        taste = self._neutral_taste()
        ceiling = Decimal('15.00')
        product = make_product(0, price=None, rating=4.0)
        self.assertEqual(services_swipe._price_fit(product, ceiling), 1.0)
        self.assertFalse(services_swipe._is_stretch(product, ceiling))


class StretchCapTests(SwipeTestBase):
    """
    Scored decks: at most `price_stretch_slots` cards above the member's
    price ceiling, only >=4.0-rated beers may hold a slot, and the kept
    card is always the highest-rated qualifying one.
    """

    def _neutral_taste(self):
        return {'styles': {}, 'totals': {}, 'total_swipes': 20,
                'price': {'count': 0, 'p50': None, 'p90': None}}

    def _pool(self, expensive_specs):
        """20 affordable cards (<=ceiling) + the given (price, rating) stretch cards."""
        cheap = [make_product(i, price='4.50', rating=3.5) for i in range(20)]
        expensive = [
            make_product(20 + i, price=price, rating=rating)
            for i, (price, rating) in enumerate(expensive_specs)
        ]
        return cheap + expensive

    def test_at_most_stretch_slots_survive_and_highest_rated_wins(self):
        ceiling = Decimal('15.00')
        pool = self._pool([
            ('20.00', 4.8),
            ('21.00', 4.5),
            ('22.00', 4.2),
        ])
        taste = self._neutral_taste()
        deck_size = 13  # < len(pool), so unpicked cheap cards remain as swap-in fodder

        picked = services_swipe._assemble_deck(
            pool, taste, deck_size, self.user, timezone.localdate(), ceiling, 1,
        )

        self.assertEqual(len(picked), deck_size)
        stretch = [p for p in picked if Decimal(str(p['price'])) > ceiling]
        self.assertEqual(len(stretch), 1)
        self.assertEqual(stretch[0]['id'], 1020)  # the 4.8-rated one

    def test_stretch_slots_zero_yields_no_above_ceiling_cards(self):
        ceiling = Decimal('15.00')
        pool = self._pool([
            ('20.00', 4.8),
            ('21.00', 4.5),
            ('22.00', 4.2),
        ])
        taste = self._neutral_taste()
        deck_size = 13

        picked = services_swipe._assemble_deck(
            pool, taste, deck_size, self.user, timezone.localdate(), ceiling, 0,
        )

        self.assertEqual(len(picked), deck_size)
        stretch = [p for p in picked if Decimal(str(p['price'])) > ceiling]
        self.assertEqual(stretch, [])

    def test_sub_4_0_rated_expensive_beers_never_stretch(self):
        ceiling = Decimal('15.00')
        pool = self._pool([
            ('20.00', 3.9),    # below the 4.0 qualification threshold
            ('21.00', None),   # unrated never qualifies
        ])
        taste = self._neutral_taste()
        deck_size = 13

        picked = services_swipe._assemble_deck(
            pool, taste, deck_size, self.user, timezone.localdate(), ceiling, 1,
        )

        self.assertEqual(len(picked), deck_size)
        stretch = [p for p in picked if Decimal(str(p['price'])) > ceiling]
        self.assertEqual(stretch, [])


class ExclusionTests(SwipeTestBase):

    def _pool_ids(self):
        SwipeDeck.objects.all().delete()
        cfg = SwipeSettings.load()
        pool = services_swipe._candidate_pool(
            self.user, services_swipe._get_rich_products(), cfg
        )
        return {str(p['id']) for p in pool}

    def _swipe_row(self, product, verdict, updated_days_ago=0):
        row = BeerSwipe.objects.create(
            user=self.user, product_id=str(product['id']), verdict=verdict,
            deck_date=timezone.localdate(), style=product['style'],
            variant_id=product['variant_id'],
        )
        if updated_days_ago:
            BeerSwipe.objects.filter(pk=row.pk).update(
                updated_at=timezone.now() - timedelta(days=updated_days_ago)
            )
        return row

    def test_liked_never_returns(self):
        self._swipe_row(self.products[0], BeerSwipe.VERDICT_LIKE,
                        updated_days_ago=900)
        self.assertNotIn('1000', self._pool_ids())

    def test_dislike_cooldown(self):
        self._swipe_row(self.products[1], BeerSwipe.VERDICT_DISLIKE,
                        updated_days_ago=10)
        self.assertNotIn('1001', self._pool_ids())

    def test_dislike_outside_cooldown_is_eligible_again(self):
        self._swipe_row(self.products[1], BeerSwipe.VERDICT_DISLIKE,
                        updated_days_ago=200)
        self.assertIn('1001', self._pool_ids())

    def test_skip_cooldown(self):
        self._swipe_row(self.products[2], BeerSwipe.VERDICT_SKIP,
                        updated_days_ago=3)
        self.assertNotIn('1002', self._pool_ids())

    def test_skip_outside_cooldown_is_eligible_again(self):
        self._swipe_row(self.products[2], BeerSwipe.VERDICT_SKIP,
                        updated_days_ago=30)
        self.assertIn('1002', self._pool_ids())

    def test_favorites_excluded_by_variant_id(self):
        Favorite.objects.create(
            user=self.user, beer_id='abc',
            variant_id=self.products[3]['variant_id'],
            title=self.products[3]['title'],
        )
        self.assertNotIn('1003', self._pool_ids())

    def test_excluded_tags(self):
        products = [make_product(i) for i in range(5)]
        products[0]['tags'] = ['bier', 'App-Only']  # case-insensitive match
        products[1]['tags'] = ['presale']
        prime_cache(products)
        pool = self._pool_ids()
        self.assertNotIn('1000', pool)
        self.assertNotIn('1001', pool)
        self.assertIn('1002', pool)

    def test_excluded_product_types(self):
        products = [make_product(i) for i in range(5)]
        products[4]['product_type'] = 'Merchandise'
        prime_cache(products)
        cfg = SwipeSettings.load()
        cfg.excluded_product_types = 'merchandise, glaswerk'
        cfg.save()
        self.assertNotIn('1004', self._pool_ids())

    def test_default_settings_exclude_fee_product_type(self):
        """Fee/FeeFlex Fee is excluded out of the box, no admin tuning needed."""
        products = [make_product(i) for i in range(5)]
        products[0]['product_type'] = 'Fee'
        products[1]['product_type'] = 'FeeFlex Fee'
        prime_cache(products)
        pool = self._pool_ids()
        self.assertNotIn('1000', pool)
        self.assertNotIn('1001', pool)
        self.assertIn('1002', pool)


class MinimumCardDataTests(SwipeTestBase):
    """
    A card with zero judgeable beer data (no style, no abv, no untappd
    rating) teaches us nothing and looks broken — this is how pure
    glassware/merch (e.g. "3 Fonteinen glas groot": empty style, no abv, no
    untappd data) slips through the structural requires_shipping filter.
    Title matching is deliberately never used: many real beers have
    "glas"/"glass" in the title.
    """

    def _pool_ids(self, products):
        prime_cache(products)
        SwipeDeck.objects.all().delete()
        cfg = SwipeSettings.load()
        pool = services_swipe._candidate_pool(
            self.user, services_swipe._get_rich_products(), cfg
        )
        return {str(p['id']) for p in pool}

    def _no_data_product(self, index):
        product = make_product(index, style='')
        product['abv'] = None
        product['untappd_rating'] = None
        return product

    def test_product_with_zero_judgeable_data_is_excluded(self):
        products = [make_product(i) for i in range(4)]
        products[0] = self._no_data_product(0)
        pool = self._pool_ids(products)
        self.assertNotIn('1000', pool)
        self.assertIn('1001', pool)

    def test_product_with_only_style_stays_in(self):
        products = [make_product(i) for i in range(4)]
        products[0] = self._no_data_product(0)
        products[0]['style'] = 'Glaswerk'
        pool = self._pool_ids(products)
        self.assertIn('1000', pool)

    def test_product_with_only_abv_stays_in(self):
        products = [make_product(i) for i in range(4)]
        products[0] = self._no_data_product(0)
        products[0]['abv'] = 6.5
        pool = self._pool_ids(products)
        self.assertIn('1000', pool)

    def test_product_with_only_untappd_rating_stays_in(self):
        products = [make_product(i) for i in range(4)]
        products[0] = self._no_data_product(0)
        products[0]['untappd_rating'] = 4.2
        pool = self._pool_ids(products)
        self.assertIn('1000', pool)

    def test_skip_count_is_logged_once_per_pool_build(self):
        products = [make_product(i) for i in range(4)]
        products[0] = self._no_data_product(0)
        products[1] = self._no_data_product(1)
        with patch.object(services_swipe.logger, 'info') as mock_info:
            pool = self._pool_ids(products)
        self.assertNotIn('1000', pool)
        self.assertNotIn('1001', pool)
        skip_logs = [
            call for call in mock_info.call_args_list
            if 'no judgeable beer data' in str(call)
        ]
        self.assertEqual(len(skip_logs), 1)
        self.assertIn('2', str(skip_logs[0]))

    def test_no_log_when_nothing_is_skipped(self):
        products = [make_product(i) for i in range(4)]
        with patch.object(services_swipe.logger, 'info') as mock_info:
            self._pool_ids(products)
        skip_logs = [
            call for call in mock_info.call_args_list
            if 'no judgeable beer data' in str(call)
        ]
        self.assertEqual(skip_logs, [])


class ExcludedStyleTests(SwipeTestBase):
    """
    Styles on the excluded_styles list never enter the pool. Live finding
    2026-12-15: glasses carry soort_bier 'Glazen', a legitimate-looking
    STYLE — and the cold-start deck picks the best product per style, so
    nearly every brand-new member was dealt a glass.
    """

    def _pool_ids(self, products):
        prime_cache(products)
        SwipeDeck.objects.all().delete()
        cfg = SwipeSettings.load()
        pool = services_swipe._candidate_pool(
            self.user, services_swipe._get_rich_products(), cfg
        )
        return {str(p['id']) for p in pool}

    def test_glazen_style_excluded_by_default(self):
        products = [make_product(i) for i in range(4)]
        products[0]['style'] = 'Glazen'
        pool = self._pool_ids(products)
        self.assertNotIn('1000', pool)
        self.assertIn('1001', pool)

    def test_exclusion_is_case_insensitive_and_admin_tunable(self):
        cfg = SwipeSettings.load()
        cfg.excluded_styles = 'glazen, Medebier'
        cfg.save()
        products = [make_product(i) for i in range(4)]
        products[0]['style'] = 'GLAZEN'
        products[1]['style'] = 'medebier'
        pool = self._pool_ids(products)
        self.assertNotIn('1000', pool)
        self.assertNotIn('1001', pool)
        self.assertIn('1002', pool)


class ImageRequiredTests(SwipeTestBase):
    """
    A swipe card with no photo is useless, even when it carries real beer
    data (style/abv/untappd rating) — production has real beers like this
    (e.g. "Cantillon Kriek 100% Lambic Bio 2024") that must never be served.
    """

    def _pool_ids(self, products):
        prime_cache(products)
        SwipeDeck.objects.all().delete()
        cfg = SwipeSettings.load()
        pool = services_swipe._candidate_pool(
            self.user, services_swipe._get_rich_products(), cfg
        )
        return {str(p['id']) for p in pool}

    def test_product_without_image_is_excluded_from_pool(self):
        products = [make_product(i) for i in range(4)]
        products[0]['image_url'] = ''
        pool = self._pool_ids(products)
        self.assertNotIn('1000', pool)
        self.assertIn('1001', pool)

    def test_product_with_whitespace_only_image_is_excluded(self):
        products = [make_product(i) for i in range(4)]
        products[0]['image_url'] = '   '
        pool = self._pool_ids(products)
        self.assertNotIn('1000', pool)

    def test_identical_product_with_image_stays_in(self):
        products = [make_product(i) for i in range(2)]
        products[0]['image_url'] = ''
        pool = self._pool_ids(products)
        self.assertNotIn('1000', pool)
        self.assertIn('1001', pool)

    def test_image_less_product_never_appears_in_a_generated_deck(self):
        cfg = SwipeSettings.load()
        cfg.deck_size = 5
        cfg.save()
        products = [make_product(i) for i in range(5)]
        products[0]['image_url'] = ''
        prime_cache(products)

        deck = get_or_create_deck(self.user)
        self.assertNotIn('1000', deck.product_ids)
        # the remaining 4 image-having products fill the (short) deck
        self.assertEqual(len(deck.product_ids), 4)

    def test_skip_count_is_logged_once_per_pool_build(self):
        products = [make_product(i) for i in range(4)]
        products[0]['image_url'] = ''
        products[1]['image_url'] = ''
        with patch.object(services_swipe.logger, 'info') as mock_info:
            pool = self._pool_ids(products)
        self.assertNotIn('1000', pool)
        self.assertNotIn('1001', pool)
        skip_logs = [
            call for call in mock_info.call_args_list
            if 'no image_url' in str(call)
        ]
        self.assertEqual(len(skip_logs), 1)
        self.assertIn('2', str(skip_logs[0]))


class RecordSwipeTests(SwipeTestBase):

    def setUp(self):
        super().setUp()
        self.deck = get_or_create_deck(self.user)
        self.deck_ids = self.deck.product_ids

    def test_bad_verdict_is_rejected(self):
        response = self.client.post('/api/recommendations/swipe/', {
            'product_id': self.deck_ids[0], 'verdict': 'love',
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('error', response.json())
        self.assertFalse(BeerSwipe.objects.exists())

    def test_missing_product_id_is_rejected(self):
        response = self.client.post('/api/recommendations/swipe/',
                                    {'verdict': 'like'}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_product_outside_deck_is_rejected(self):
        outsider = next(
            str(p['id']) for p in self.products
            if str(p['id']) not in self.deck_ids
        )
        response = self.client.post('/api/recommendations/swipe/', {
            'product_id': outsider, 'verdict': 'like',
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(BeerSwipe.objects.exists())

    def test_swipe_records_snapshot_and_decrements_remaining(self):
        product_id = self.deck_ids[0]
        response = self.client.post('/api/recommendations/swipe/', {
            'product_id': product_id, 'verdict': 'like',
        }, format='json')
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body['recorded'])
        self.assertEqual(body['remaining'], len(self.deck_ids) - 1)
        self.assertFalse(body['completed'])

        swipe = BeerSwipe.objects.get(user=self.user, product_id=product_id)
        product = next(p for p in self.products if str(p['id']) == product_id)
        self.assertEqual(swipe.verdict, 'like')
        self.assertEqual(swipe.title, product['title'])
        self.assertEqual(swipe.style, product['style'])
        self.assertEqual(swipe.variant_id, product['variant_id'])
        self.assertEqual(swipe.price, Decimal('4.50'))
        self.assertEqual(swipe.deck_date, timezone.localdate())
        self.assertEqual(swipe.times_swiped, 1)

    def test_reposting_same_day_updates_verdict_without_counting_again(self):
        product_id = self.deck_ids[0]
        for verdict in ('like', 'dislike', 'dislike'):
            response = self.client.post('/api/recommendations/swipe/', {
                'product_id': product_id, 'verdict': verdict,
            }, format='json')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()['remaining'], len(self.deck_ids) - 1)

        self.assertEqual(BeerSwipe.objects.filter(user=self.user).count(), 1)
        swipe = BeerSwipe.objects.get(user=self.user, product_id=product_id)
        self.assertEqual(swipe.verdict, 'dislike')
        self.assertEqual(swipe.times_swiped, 1)

    def test_times_swiped_increments_on_a_later_deck_day(self):
        product = self.products[0]
        BeerSwipe.objects.create(
            user=self.user, product_id=str(product['id']),
            verdict=BeerSwipe.VERDICT_DISLIKE,
            deck_date=timezone.localdate() - timedelta(days=200),
        )
        BeerSwipe.objects.filter(user=self.user).update(
            updated_at=timezone.now() - timedelta(days=200)
        )
        SwipeDeck.objects.all().delete()
        # Force the product into today's deck by shrinking the catalogue
        prime_cache([product])
        remaining, completed, _position = record_swipe(self.user, str(product['id']), 'like')
        self.assertEqual(remaining, 0)
        self.assertTrue(completed)

        swipe = BeerSwipe.objects.get(user=self.user, product_id=str(product['id']))
        self.assertEqual(swipe.times_swiped, 2)
        self.assertEqual(swipe.deck_date, timezone.localdate())

    def test_deck_completion_is_stamped_once(self):
        for index, product_id in enumerate(self.deck_ids):
            response = self.client.post('/api/recommendations/swipe/', {
                'product_id': product_id, 'verdict': 'skip',
            }, format='json')
            body = response.json()
            expected_completed = index == len(self.deck_ids) - 1
            self.assertEqual(body['completed'], expected_completed)

        self.deck.refresh_from_db()
        self.assertIsNotNone(self.deck.completed_at)
        stamped_at = self.deck.completed_at

        # Re-posting after completion must not move the timestamp
        self.client.post('/api/recommendations/swipe/', {
            'product_id': self.deck_ids[0], 'verdict': 'like',
        }, format='json')
        self.deck.refresh_from_db()
        self.assertEqual(self.deck.completed_at, stamped_at)

    def test_cards_missing_from_cache_do_not_block_completion(self):
        """A card that sold out overnight is dropped, not left pending."""
        survivors = [
            p for p in self.products if str(p['id']) in self.deck_ids[:3]
        ]
        prime_cache(survivors)
        for product in survivors:
            self.client.post('/api/recommendations/swipe/', {
                'product_id': str(product['id']), 'verdict': 'like',
            }, format='json')

        data = self.client.get('/api/recommendations/swipe/deck/').json()
        self.assertEqual(data['remaining'], 0)
        self.assertTrue(data['completed'])
        self.assertEqual(len(data['cards']), 0)
        self.assertEqual(len(data['liked_today']), 3)


class AnalyticsEventTests(SwipeTestBase):

    def test_swipe_and_completion_events(self):
        from analytics.models import UsageEvent

        deck_ids = get_or_create_deck(self.user).product_ids
        for product_id in deck_ids:
            self.client.post('/api/recommendations/swipe/', {
                'product_id': product_id, 'verdict': 'skip',
            }, format='json')

        swipes = UsageEvent.objects.filter(
            user=self.user, event_type='bierhoppen_swipe'
        )
        self.assertEqual(swipes.count(), len(deck_ids))
        self.assertEqual(swipes.first().metadata.get('verdict'), 'skip')

        # position metadata matches each card's 0-based spot in the deck
        for index, product_id in enumerate(deck_ids):
            event = swipes.get(metadata__product_id=product_id)
            self.assertEqual(event.metadata.get('position'), index)

        # Completion fires exactly once, also after re-posting a card
        self.client.post('/api/recommendations/swipe/', {
            'product_id': deck_ids[0], 'verdict': 'like',
        }, format='json')
        self.assertEqual(
            UsageEvent.objects.filter(
                user=self.user, event_type='bierhoppen_deck_completed'
            ).count(),
            1,
        )


class SwipeEventTests(SwipeTestBase):

    def test_every_record_swipe_appends_exactly_one_event(self):
        deck_ids = get_or_create_deck(self.user).product_ids
        record_swipe(self.user, deck_ids[0], 'like')
        record_swipe(self.user, deck_ids[0], 'like')   # idempotent re-post
        record_swipe(self.user, deck_ids[0], 'dislike')
        record_swipe(self.user, deck_ids[1], 'skip')

        events = list(SwipeEvent.objects.filter(user=self.user).order_by('id'))
        self.assertEqual(len(events), 4)
        self.assertEqual([e.verdict for e in events],
                         ['like', 'like', 'dislike', 'skip'])
        self.assertTrue(all(e.source == SwipeEvent.SOURCE_DECK for e in events))
        self.assertEqual(events[0].product_id, deck_ids[0])
        self.assertEqual(events[0].deck_date, timezone.localdate())
        # Snapshot fields come from the card
        self.assertTrue(events[0].style)
        self.assertTrue(events[0].vendor)
        self.assertEqual(events[0].abv, Decimal('6.5'))

        # The aggregate is still one row per (user, product)
        self.assertEqual(BeerSwipe.objects.filter(user=self.user).count(), 2)
        self.assertEqual(
            BeerSwipe.objects.get(user=self.user, product_id=deck_ids[0]).verdict,
            'dislike',
        )

    def test_event_carries_price_and_untappd_rating_snapshot(self):
        """Future ML needs price-at-swipe-time; it cannot be backfilled."""
        deck_ids = get_or_create_deck(self.user).product_ids
        record_swipe(self.user, deck_ids[0], 'like')

        event = SwipeEvent.objects.get(user=self.user, product_id=deck_ids[0])
        self.assertEqual(event.price, Decimal('4.50'))
        self.assertEqual(event.untappd_rating, Decimal('4.0'))

    def test_unlike_appends_an_unlike_event(self):
        deck_ids = get_or_create_deck(self.user).product_ids
        record_swipe(self.user, deck_ids[0], 'like')
        SwipeEvent.objects.all().delete()

        response = self.client.delete(
            f"/api/recommendations/swipe/liked/{deck_ids[0]}/"
        )
        self.assertEqual(response.status_code, 200)

        event = SwipeEvent.objects.get(user=self.user)
        self.assertEqual(event.source, SwipeEvent.SOURCE_UNLIKE)
        self.assertEqual(event.verdict, 'skip')
        self.assertEqual(event.product_id, deck_ids[0])


class LikedListTests(SwipeTestBase):

    def setUp(self):
        super().setUp()
        self.deck_ids = get_or_create_deck(self.user).product_ids
        self.liked = self.deck_ids[:3]
        for product_id in self.liked:
            record_swipe(self.user, product_id, 'like')

    def test_liked_list_newest_first_with_buyable_flag(self):
        response = self.client.get('/api/recommendations/swipe/liked/')
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body['count'], 3)
        self.assertEqual(
            [beer['product_id'] for beer in body['beers']],
            list(reversed(self.liked)),
        )
        for beer in body['beers']:
            self.assertTrue(beer['buyable'])
            self.assertTrue(beer['cart_url'].startswith(
                'https://houseofbeers.nl/cart/add?id='))
            self.assertTrue(beer['cart_url'].endswith(
                '&attributes[source]=app-bierhoppen'))
            self.assertIn('liked_at', beer)
            self.assertIn('is_favorite', beer)
            # Catalogue extras the mobile LikedBeer type expects
            self.assertEqual(beer['untappd_checkins'], 120)
            self.assertEqual(beer['country'], 'Nederland')
            self.assertEqual(beer['volume'], '33cl')

    def test_unbuyable_liked_beer_has_no_cart_url(self):
        remaining = [p for p in self.products if str(p['id']) != self.liked[0]]
        prime_cache(remaining)

        body = self.client.get('/api/recommendations/swipe/liked/').json()
        gone = next(b for b in body['beers'] if b['product_id'] == self.liked[0])
        self.assertFalse(gone['buyable'])
        self.assertIsNone(gone['cart_url'])
        self.assertTrue(gone['title'])  # snapshot still renders
        self.assertIsNone(gone['country'])
        self.assertIsNone(gone['untappd_checkins'])

    def test_cart_link_for_selection(self):
        response = self.client.post('/api/recommendations/swipe/liked/cart/', {
            'product_ids': self.liked[:2],
        }, format='json')
        self.assertEqual(response.status_code, 200)
        cart_url = response.json()['cart_url']
        self.assertEqual(response.json()['item_count'], 2)

        variants = [
            next(p['variant_id'] for p in self.products if str(p['id']) == pid)
            for pid in self.liked[:2]
        ]
        # Additive multi-add (PO decision 2026-12-16), never the replacing
        # /cart/<a>:1,<b>:1 permalink.
        self.assertTrue(cart_url.startswith('https://houseofbeers.nl/cart/add?'))
        for variant in variants:
            self.assertEqual(cart_url.count(f"id[]={variant}"), 1)
        self.assertIn('attributes[source]=app-bierhoppen', cart_url)

    def test_cart_link_requires_a_buyable_selection(self):
        prime_cache([p for p in self.products
                     if str(p['id']) not in self.liked])
        response = self.client.post('/api/recommendations/swipe/liked/cart/', {
            'product_ids': self.liked,
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('error', response.json())

    def test_cart_link_rejects_empty_body(self):
        response = self.client.post('/api/recommendations/swipe/liked/cart/',
                                    {'product_ids': []}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_unlike_flips_the_row_to_skip(self):
        response = self.client.delete(
            f"/api/recommendations/swipe/liked/{self.liked[0]}/"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'removed': True})

        swipe = BeerSwipe.objects.get(user=self.user, product_id=self.liked[0])
        self.assertEqual(swipe.verdict, 'skip')
        body = self.client.get('/api/recommendations/swipe/liked/').json()
        self.assertEqual(body['count'], 2)

    def test_unlike_unknown_product_is_a_json_404(self):
        response = self.client.delete('/api/recommendations/swipe/liked/404404/')
        self.assertEqual(response.status_code, 404)
        self.assertIn('error', response.json())


class FeedbackPayloadTests(SwipeTestBase):

    def test_none_without_swipes(self):
        self.assertIsNone(get_feedback_payload(self.user))

    def test_shape_and_ordering(self):
        deck_ids = get_or_create_deck(self.user).product_ids
        record_swipe(self.user, deck_ids[0], 'like')
        record_swipe(self.user, deck_ids[1], 'dislike')
        record_swipe(self.user, deck_ids[2], 'skip')
        record_swipe(self.user, deck_ids[3], 'like')

        payload = get_feedback_payload(self.user)
        self.assertEqual(set(payload), {'liked_ids', 'disliked_ids', 'skipped_ids'})
        self.assertEqual(payload['liked_ids'], [deck_ids[3], deck_ids[0]])
        self.assertEqual(payload['disliked_ids'], [deck_ids[1]])
        self.assertEqual(payload['skipped_ids'], [deck_ids[2]])

    def test_lists_are_capped(self):
        today = timezone.localdate()
        BeerSwipe.objects.bulk_create([
            BeerSwipe(user=self.user, product_id=f"p{i}",
                      verdict=BeerSwipe.VERDICT_LIKE, deck_date=today)
            for i in range(services_swipe.FEEDBACK_CAP + 25)
        ])
        payload = get_feedback_payload(self.user)
        self.assertEqual(len(payload['liked_ids']), services_swipe.FEEDBACK_CAP)


class FeedbackAttachmentTests(SwipeTestBase):
    """The recommender proxy must carry the caller's swipes."""

    def setUp(self):
        super().setUp()
        deck_ids = get_or_create_deck(self.user).product_ids
        record_swipe(self.user, deck_ids[0], 'like')
        record_swipe(self.user, deck_ids[1], 'dislike')
        self.liked_id = deck_ids[0]
        self.disliked_id = deck_ids[1]

    def _service(self):
        from recommendations.services import RecommendationService
        return RecommendationService()

    def test_recommendations_payload_carries_feedback(self):
        with patch.object(self._service().__class__, '_make_request',
                          return_value={'recommendations': []}) as mocked:
            self._service().get_recommendations(email=self.user.email)

        payload = mocked.call_args.kwargs['json']
        self.assertEqual(payload['feedback']['liked_ids'], [self.liked_id])
        self.assertEqual(payload['feedback']['disliked_ids'], [self.disliked_id])

    def test_sixpack_payload_carries_feedback(self):
        with patch.object(self._service().__class__, '_make_request',
                          return_value={'beers': []}) as mocked:
            self._service().get_sixpack(email=self.user.email, budget=30)

        payload = mocked.call_args.kwargs['json']
        self.assertEqual(payload['feedback']['liked_ids'], [self.liked_id])

    def test_feedback_resolved_via_untappd_username(self):
        from recommendations.models import UntappdProfile
        UntappdProfile.objects.create(user=self.user, username='hopper')

        with patch.object(self._service().__class__, '_make_request',
                          return_value={'recommendations': []}) as mocked:
            self._service().get_recommendations(username='hopper')

        payload = mocked.call_args.kwargs['json']
        self.assertEqual(payload['feedback']['liked_ids'], [self.liked_id])

    def test_no_feedback_key_for_an_unknown_identity(self):
        with patch.object(self._service().__class__, '_make_request',
                          return_value={'recommendations': []}) as mocked:
            self._service().get_recommendations(email='nobody@example.com')

        self.assertNotIn('feedback', mocked.call_args.kwargs['json'])


class TasteProfileTaskTests(SwipeTestBase):

    def test_task_writes_aggregates(self):
        from recommendations.tasks_swipe import recompute_taste_profiles

        today = timezone.localdate()
        BeerSwipe.objects.create(
            user=self.user, product_id='1', verdict='like', deck_date=today,
            style='IPA', vendor='Brouwerij A', abv=Decimal('6.0'), price=Decimal('5.00'),
        )
        BeerSwipe.objects.create(
            user=self.user, product_id='2', verdict='like', deck_date=today,
            style='IPA', vendor='Brouwerij A', abv=Decimal('8.0'), price=Decimal('9.00'),
        )
        BeerSwipe.objects.create(
            user=self.user, product_id='3', verdict='dislike', deck_date=today,
            style='Stout', vendor='Brouwerij B', abv=Decimal('11.0'),
        )
        BeerSwipe.objects.create(
            user=self.user, product_id='4', verdict='skip', deck_date=today,
            style='Sour', vendor='Brouwerij C',
        )

        result = recompute_taste_profiles()
        self.assertEqual(result['updated'], 1)

        profile = UserTasteProfile.objects.get(user=self.user)
        self.assertEqual(profile.total_likes, 2)
        self.assertEqual(profile.total_dislikes, 1)
        self.assertEqual(profile.total_skips, 1)
        self.assertEqual(profile.style_affinity['IPA']['likes'], 2)
        self.assertAlmostEqual(profile.style_affinity['IPA']['affinity'], 0.75)
        self.assertEqual(profile.style_affinity['Stout']['dislikes'], 1)
        self.assertAlmostEqual(profile.style_affinity['Stout']['affinity'], 1 / 3, places=3)
        self.assertEqual(profile.style_affinity['Sour']['skips'], 1)
        # Breweries count LIKES only
        self.assertEqual(profile.brewery_affinity, {'Brouwerij A': 2})
        self.assertEqual(profile.abv_pref['mean'], 7.0)
        self.assertEqual(profile.abv_pref['p25'], 6.0)
        self.assertEqual(profile.abv_pref['p75'], 8.0)
        # price_pref distilled from the two liked beers' snapshot prices
        self.assertEqual(profile.price_pref['count'], 2)
        self.assertEqual(profile.price_pref['p50'], 5.0)
        self.assertEqual(profile.price_pref['p90'], 9.0)
        self.assertIsNotNone(profile.computed_at)

    def test_price_pref_empty_without_liked_prices(self):
        from recommendations.tasks_swipe import recompute_taste_profiles

        BeerSwipe.objects.create(
            user=self.user, product_id='1', verdict='like',
            deck_date=timezone.localdate(), style='IPA',  # no price snapshot
        )
        recompute_taste_profiles()
        profile = UserTasteProfile.objects.get(user=self.user)
        self.assertEqual(profile.price_pref, {})

    def test_task_skips_users_whose_profile_is_current(self):
        from recommendations.tasks_swipe import recompute_taste_profiles

        BeerSwipe.objects.create(
            user=self.user, product_id='1', verdict='like',
            deck_date=timezone.localdate(), style='IPA',
        )
        self.assertEqual(recompute_taste_profiles()['updated'], 1)
        self.assertEqual(recompute_taste_profiles()['candidates'], 0)

    def test_task_ignores_users_without_swipes(self):
        from recommendations.tasks_swipe import recompute_taste_profiles

        User.objects.create_user(email='quiet@example.com', password='pw12345!',
                                 username='quiet@example.com')
        self.assertEqual(recompute_taste_profiles()['candidates'], 0)


class AuthenticationTests(SwipeTestBase):

    def test_endpoints_require_auth(self):
        anonymous = APIClient()
        for method, url in (
            ('get', '/api/recommendations/swipe/deck/'),
            ('post', '/api/recommendations/swipe/'),
            ('get', '/api/recommendations/swipe/liked/'),
            ('post', '/api/recommendations/swipe/liked/cart/'),
            ('delete', '/api/recommendations/swipe/liked/1/'),
        ):
            response = getattr(anonymous, method)(url)
            self.assertIn(response.status_code, (401, 403), f"{method} {url}")


class DeckGiftIntegrationTests(SwipeTestBase):
    """
    Bierhoppen deck gifts riding along in the swipe deck. The loyalty-side
    offer/claim/decline logic itself is covered by
    loyalty/test_deck_gifts.py — this covers the deck integration point:
    gift serialization in the GET response, the respond endpoint, and that
    a gift-service failure never breaks deck generation.
    """

    def _make_gift(self, **kwargs):
        from loyalty.models import DeckGift

        today = timezone.localdate()
        defaults = dict(
            name='Test cadeau', card_title='Een cadeautje!', card_body='Verras jezelf!',
            gift_type=DeckGift.TYPE_POINTS, points=50,
            mode=DeckGift.MODE_FIXED,
            window_start=today - timedelta(days=1), window_end=today + timedelta(days=1),
            active=True,
        )
        defaults.update(kwargs)
        return DeckGift.objects.create(**defaults)

    def test_deck_without_gift_reports_null(self):
        response = self.client.get('/api/recommendations/swipe/deck/')
        self.assertEqual(response.status_code, 200)
        self.assertIn('gift', response.json())
        self.assertIsNone(response.json()['gift'])

    def test_deck_with_fixed_gift_is_offered(self):
        gift = self._make_gift()

        response = self.client.get('/api/recommendations/swipe/deck/')
        body = response.json()
        self.assertIsNotNone(body['gift'])
        self.assertEqual(body['gift']['gift_id'], gift.id)
        self.assertEqual(body['gift']['status'], 'offered')
        self.assertEqual(body['gift']['gift_type'], 'points')
        self.assertEqual(body['gift']['points'], 50)
        self.assertIsNone(body['gift']['claim'])
        self.assertIn(body['gift']['position'], range(0, len(body['cards']) + 1))

        # Re-fetching the same day's deck doesn't re-roll or duplicate.
        response2 = self.client.get('/api/recommendations/swipe/deck/')
        self.assertEqual(response2.json()['gift']['gift_id'], gift.id)

    def test_gift_outside_window_is_null(self):
        today = timezone.localdate()
        self._make_gift(
            window_start=today + timedelta(days=5),
            window_end=today + timedelta(days=10),
        )
        response = self.client.get('/api/recommendations/swipe/deck/')
        self.assertIsNone(response.json()['gift'])

    def test_claim_points_gift_via_respond_endpoint(self):
        gift = self._make_gift()
        self.client.get('/api/recommendations/swipe/deck/')  # offers it

        response = self.client.post(
            '/api/recommendations/swipe/gift/respond/',
            {'gift_id': gift.id, 'verdict': 'claim'},
            format='json',
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()['gift']
        self.assertEqual(body['status'], 'claimed')
        self.assertEqual(body['claim']['points_awarded'], 50)
        self.assertIsNone(body['claim']['discount_code'])

        # Reflected on the next deck GET too.
        deck_response = self.client.get('/api/recommendations/swipe/deck/')
        self.assertEqual(deck_response.json()['gift']['status'], 'claimed')

    def test_decline_gift_via_respond_endpoint(self):
        gift = self._make_gift()
        self.client.get('/api/recommendations/swipe/deck/')

        response = self.client.post(
            '/api/recommendations/swipe/gift/respond/',
            {'gift_id': gift.id, 'verdict': 'decline'},
            format='json',
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['gift']['status'], 'declined')

    def test_claim_discount_gift_mint_failure_returns_502(self):
        from loyalty.models import DeckGift

        gift = self._make_gift(
            gift_type=DeckGift.TYPE_DISCOUNT_CODE,
            discount_type='fixed_amount', discount_value=Decimal('5.00'),
            points=0,
        )
        self.client.get('/api/recommendations/swipe/deck/')

        with patch('loyalty.services.discounts.create_discount_code') as mock_create:
            mock_create.return_value = None
            response = self.client.post(
                '/api/recommendations/swipe/gift/respond/',
                {'gift_id': gift.id, 'verdict': 'claim'},
                format='json',
            )

        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()['error'], 'mint_failed')

        from loyalty.models import DeckGiftAward
        award = DeckGiftAward.objects.get(gift=gift, user=self.user)
        self.assertEqual(award.status, DeckGiftAward.STATUS_OFFERED)

    def test_respond_without_offer_returns_404(self):
        gift = self._make_gift()
        # Never fetched the deck, so there is no DeckGiftAward for this gift.
        response = self.client.post(
            '/api/recommendations/swipe/gift/respond/',
            {'gift_id': gift.id, 'verdict': 'claim'},
            format='json',
        )
        self.assertEqual(response.status_code, 404)

    def test_gift_service_exception_does_not_break_deck(self):
        self._make_gift()

        with patch('loyalty.services.gifts.offer_gift_for_deck') as mock_offer:
            mock_offer.side_effect = Exception("boom")
            response = self.client.get('/api/recommendations/swipe/deck/')

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body['enabled'])
        self.assertIsNone(body['gift'])
        self.assertGreater(len(body['cards']), 0)
