"""
The failed-fetch cool-down on the rich product cache: while the catalog
cache is cold AND the last inline fetch failed, requests must not re-walk
the Shopify catalog (throttle protection, observed live 2026-12-14).
"""

from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase

from .services_swipe import (
    RICH_FETCH_FAILED_KEY,
    RICH_PRODUCT_CACHE_KEY,
    _get_rich_products,
)


class RichFetchCooldownTests(TestCase):
    def setUp(self):
        cache.delete(RICH_PRODUCT_CACHE_KEY)
        cache.delete(RICH_FETCH_FAILED_KEY)

    def tearDown(self):
        cache.delete(RICH_PRODUCT_CACHE_KEY)
        cache.delete(RICH_FETCH_FAILED_KEY)

    def _mock_fetch(self, result):
        return patch(
            'users.services.shopify.ShopifyService.get_active_products_rich',
            return_value=result,
        )

    def test_failed_fetch_sets_cooldown_and_blocks_refetch(self):
        with self._mock_fetch([]) as fetch:
            self.assertEqual(_get_rich_products(), [])
            self.assertEqual(fetch.call_count, 1)
            self.assertTrue(cache.get(RICH_FETCH_FAILED_KEY))
            # Second call during the cool-down: no new walk.
            self.assertEqual(_get_rich_products(), [])
            self.assertEqual(fetch.call_count, 1)

    def test_cooldown_expiry_allows_retry(self):
        cache.set(RICH_FETCH_FAILED_KEY, True, 1)
        cache.delete(RICH_FETCH_FAILED_KEY)  # simulate expiry
        with self._mock_fetch([{'id': 1, 'title': 'X'}]) as fetch:
            products = _get_rich_products()
            self.assertEqual(len(products), 1)
            self.assertEqual(fetch.call_count, 1)
        self.assertEqual(cache.get(RICH_PRODUCT_CACHE_KEY), products)

    def test_successful_fetch_does_not_set_cooldown(self):
        with self._mock_fetch([{'id': 1, 'title': 'X'}]):
            _get_rich_products()
        self.assertIsNone(cache.get(RICH_FETCH_FAILED_KEY))

    def test_warm_cache_ignores_cooldown(self):
        cache.set(RICH_PRODUCT_CACHE_KEY, [{'id': 2, 'title': 'Y'}], 60)
        cache.set(RICH_FETCH_FAILED_KEY, True, 60)
        self.assertEqual(len(_get_rich_products()), 1)
