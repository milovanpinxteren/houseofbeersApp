"""
Tests for ShopifyService.get_active_products_rich() (the Bierhoppen
swipe-feature full-catalog fetch) and its cache warm in
recommendations/tasks.py:refresh_random_beer_products().

All HTTP is mocked — _graphql_request is patched directly (same idiom as
ShopifyCombinesWithTests / ShopifySetCombinesWithTests in users/tests.py) so
these tests never touch live Shopify, even with real creds in .env.
"""
import json
from unittest.mock import patch, MagicMock

from django.test import TestCase


def _variant(legacy_id='1001', price='5.00', qty=10, policy='DENY', tracked=True):
    return {
        'node': {
            'id': f'gid://shopify/ProductVariant/{legacy_id}',
            'legacyResourceId': legacy_id,
            'price': price,
            'inventoryQuantity': qty,
            'inventoryPolicy': policy,
            'inventoryItem': {'tracked': tracked},
        }
    }


def _metafield(key, value):
    return {'node': {'key': key, 'value': value, 'type': 'single_line_text_field'}}


def _default_metafields():
    return [
        _metafield('soort_bier', 'IPA'),
        _metafield('alcoholpercentage', '6.5'),
        _metafield('untappd_rating', '4.2'),
        _metafield('untappd_checkins', '150'),
        _metafield('untappd_link', json.dumps({'url': 'https://untappd.com/beer/1'})),
        _metafield('land_van_herkomst', 'Nederland'),
        _metafield('inhoud', '33cl'),
    ]


def _product_node(**overrides):
    variants = overrides.pop('variants', None)
    metafields = overrides.pop('metafields', None)
    node = {
        'id': 'gid://shopify/Product/123',
        'legacyResourceId': '123',
        'title': 'Test Beer',
        'vendor': 'Test Brewery',
        'productType': 'IPA',
        'handle': 'test-beer',
        'tags': ['NewTag', 'Limited'],
        'createdAt': '2026-01-01T00:00:00Z',
        'description': 'A nice beer. ',
        'featuredImage': {'url': 'https://cdn.shopify.com/img.jpg'},
        'variants': {'edges': [_variant()] if variants is None else variants},
        'metafields': {'edges': _default_metafields() if metafields is None else metafields},
    }
    node.update(overrides)
    return node


def _service():
    from users.services.shopify import ShopifyService
    return ShopifyService()


FROZEN_KEYS = {
    'id', 'title', 'vendor', 'product_type', 'style', 'tags', 'price',
    'variant_id', 'image_url', 'handle', 'product_url', 'created_at', 'abv',
    'untappd_rating', 'untappd_checkins', 'untappd_url', 'country', 'volume',
    'description', 'inventory',
}


class RichProductParsingTests(TestCase):
    def test_full_contract_parsed_from_plain_decimal_rating(self):
        from users.services.shopify import ShopifyService

        node = _product_node()
        parsed = ShopifyService._parse_rich_product(node)

        self.assertIsNotNone(parsed)
        self.assertEqual(set(parsed.keys()), FROZEN_KEYS)
        self.assertEqual(parsed['id'], 123)
        self.assertEqual(parsed['title'], 'Test Beer')
        self.assertEqual(parsed['vendor'], 'Test Brewery')
        self.assertEqual(parsed['product_type'], 'IPA')
        self.assertEqual(parsed['style'], 'IPA')
        self.assertEqual(parsed['tags'], ['newtag', 'limited'])
        self.assertEqual(parsed['price'], '5.00')
        self.assertEqual(parsed['variant_id'], '1001')
        self.assertEqual(parsed['image_url'], 'https://cdn.shopify.com/img.jpg')
        self.assertEqual(parsed['handle'], 'test-beer')
        self.assertEqual(parsed['product_url'], 'https://houseofbeers.nl/products/test-beer')
        self.assertEqual(parsed['created_at'], '2026-01-01T00:00:00Z')
        self.assertEqual(parsed['abv'], 6.5)
        self.assertEqual(parsed['untappd_rating'], 4.2)
        self.assertEqual(parsed['untappd_checkins'], 150)
        self.assertEqual(parsed['untappd_url'], 'https://untappd.com/beer/1')
        self.assertEqual(parsed['country'], 'Nederland')
        self.assertEqual(parsed['volume'], '33cl')
        self.assertEqual(parsed['description'], 'A nice beer.')
        self.assertEqual(parsed['inventory'], 10)

    def test_legacy_json_untappd_score_is_used_when_no_plain_rating(self):
        """Mirrors _parse_app_only_product's legacy untappd_score JSON form."""
        from users.services.shopify import ShopifyService

        metafields = [
            m for m in _default_metafields() if m['node']['key'] != 'untappd_rating'
        ]
        metafields.append(_metafield('untappd_score', json.dumps({'value': '4.75'})))
        node = _product_node(metafields=metafields)

        parsed = ShopifyService._parse_rich_product(node)
        self.assertEqual(parsed['untappd_rating'], 4.75)

    def test_plain_rating_used_when_legacy_score_absent(self):
        from users.services.shopify import ShopifyService

        node = _product_node()  # only untappd_rating, no untappd_score
        parsed = ShopifyService._parse_rich_product(node)
        self.assertEqual(parsed['untappd_rating'], 4.2)

    def test_style_falls_back_to_product_type_without_soort_bier(self):
        from users.services.shopify import ShopifyService

        metafields = [m for m in _default_metafields() if m['node']['key'] != 'soort_bier']
        node = _product_node(metafields=metafields)

        parsed = ShopifyService._parse_rich_product(node)
        self.assertEqual(parsed['style'], 'IPA')

    def test_style_empty_string_when_neither_present(self):
        from users.services.shopify import ShopifyService

        metafields = [m for m in _default_metafields() if m['node']['key'] != 'soort_bier']
        node = _product_node(metafields=metafields, productType='')

        parsed = ShopifyService._parse_rich_product(node)
        self.assertEqual(parsed['style'], '')

    def test_missing_metafields_become_none(self):
        from users.services.shopify import ShopifyService

        node = _product_node(metafields=[])
        parsed = ShopifyService._parse_rich_product(node)

        self.assertIsNone(parsed['abv'])
        self.assertIsNone(parsed['untappd_rating'])
        self.assertIsNone(parsed['untappd_checkins'])
        self.assertIsNone(parsed['untappd_url'])
        self.assertIsNone(parsed['country'])
        self.assertIsNone(parsed['volume'])
        self.assertEqual(parsed['style'], 'IPA')  # falls back to product_type

    def test_description_truncated_to_300_chars_with_ellipsis(self):
        from users.services.shopify import ShopifyService

        long_desc = 'B' * 400
        node = _product_node(description=long_desc)
        parsed = ShopifyService._parse_rich_product(node)

        self.assertEqual(parsed['description'], 'B' * 300 + '...')
        self.assertTrue(parsed['description'].endswith('...'))

    def test_short_description_untouched(self):
        from users.services.shopify import ShopifyService

        node = _product_node(description='  short one  ')
        parsed = ShopifyService._parse_rich_product(node)
        self.assertEqual(parsed['description'], 'short one')

    def test_image_url_empty_string_without_featured_image(self):
        from users.services.shopify import ShopifyService

        node = _product_node(featuredImage=None)
        parsed = ShopifyService._parse_rich_product(node)
        self.assertEqual(parsed['image_url'], '')


class RichProductPurchasabilityTests(TestCase):
    def test_out_of_stock_deny_policy_variant_excluded(self):
        from users.services.shopify import ShopifyService

        variants = [_variant(qty=0, policy='DENY', tracked=True)]
        node = _product_node(variants=variants)

        self.assertIsNone(ShopifyService._parse_rich_product(node))

    def test_untracked_inventory_variant_included_even_at_zero_stock(self):
        from users.services.shopify import ShopifyService

        variants = [_variant(qty=0, policy='DENY', tracked=False)]
        node = _product_node(variants=variants)

        parsed = ShopifyService._parse_rich_product(node)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed['inventory'], 0)

    def test_continue_policy_variant_included_at_zero_stock(self):
        from users.services.shopify import ShopifyService

        variants = [_variant(qty=0, policy='CONTINUE', tracked=True)]
        node = _product_node(variants=variants)

        self.assertIsNotNone(ShopifyService._parse_rich_product(node))

    def test_product_with_no_variants_excluded(self):
        from users.services.shopify import ShopifyService

        node = _product_node(variants=[])
        self.assertIsNone(ShopifyService._parse_rich_product(node))

    def test_first_purchasable_variant_is_chosen_over_earlier_unpurchasable_one(self):
        from users.services.shopify import ShopifyService

        variants = [
            _variant(legacy_id='1001', price='9.99', qty=0, policy='DENY', tracked=True),
            _variant(legacy_id='1002', price='5.00', qty=3, policy='DENY', tracked=True),
        ]
        node = _product_node(variants=variants)

        parsed = ShopifyService._parse_rich_product(node)
        self.assertEqual(parsed['variant_id'], '1002')
        self.assertEqual(parsed['price'], '5.00')


class RichProductPaginationTests(TestCase):
    def test_follows_pagination_across_two_pages(self):
        service = _service()

        page1 = {
            'products': {
                'pageInfo': {'hasNextPage': True, 'endCursor': 'cursor-1'},
                'edges': [{'node': _product_node(
                    legacyResourceId='111', handle='beer-one', title='Beer One',
                )}],
            }
        }
        page2 = {
            'products': {
                'pageInfo': {'hasNextPage': False, 'endCursor': None},
                'edges': [{'node': _product_node(
                    legacyResourceId='222', handle='beer-two', title='Beer Two',
                )}],
            }
        }

        with patch.object(service, '_graphql_request') as mock_gql:
            mock_gql.side_effect = [page1, page2]
            products = service.get_active_products_rich()

        self.assertEqual(mock_gql.call_count, 2)
        self.assertEqual(mock_gql.call_args_list[0].args[1], {'cursor': None})
        self.assertEqual(mock_gql.call_args_list[1].args[1], {'cursor': 'cursor-1'})
        self.assertEqual(len(products), 2)
        self.assertEqual({p['handle'] for p in products}, {'beer-one', 'beer-two'})

    def test_unpurchasable_products_are_dropped_from_the_page(self):
        service = _service()

        page = {
            'products': {
                'pageInfo': {'hasNextPage': False, 'endCursor': None},
                'edges': [
                    {'node': _product_node(
                        legacyResourceId='111', handle='buyable',
                        variants=[_variant(qty=5, policy='DENY', tracked=True)],
                    )},
                    {'node': _product_node(
                        legacyResourceId='222', handle='sold-out',
                        variants=[_variant(qty=0, policy='DENY', tracked=True)],
                    )},
                ],
            }
        }

        with patch.object(service, '_graphql_request', return_value=page):
            products = service.get_active_products_rich()

        self.assertEqual(len(products), 1)
        self.assertEqual(products[0]['handle'], 'buyable')

    def test_first_page_failure_returns_empty_list_not_an_exception(self):
        service = _service()
        with patch.object(service, '_graphql_request', return_value=None):
            products = service.get_active_products_rich()
        self.assertEqual(products, [])


class RichProductCacheWarmTests(TestCase):
    """recommendations/tasks.py:refresh_random_beer_products rich-cache warm."""

    def test_non_empty_result_is_cached_with_two_hour_ttl(self):
        from recommendations import tasks

        fake_products = [{'id': 1, 'title': 'Beer'}]
        with patch('users.services.shopify.ShopifyService') as MockService, \
             patch.object(tasks, 'cache') as mock_cache:
            instance = MockService.return_value
            instance.get_active_products.return_value = []
            instance.get_active_products_rich.return_value = fake_products

            tasks.refresh_random_beer_products()

        rich_calls = [
            c for c in mock_cache.set.call_args_list
            if c.args[0] == tasks.RICH_PRODUCT_CACHE_KEY
        ]
        self.assertEqual(len(rich_calls), 1)
        self.assertEqual(rich_calls[0].args[1], fake_products)
        self.assertEqual(rich_calls[0].args[2], tasks.RICH_PRODUCT_CACHE_TTL)
        self.assertEqual(tasks.RICH_PRODUCT_CACHE_TTL, 60 * 60 * 2)
        self.assertEqual(
            tasks.RICH_PRODUCT_CACHE_KEY,
            'recommendations:shopify_active_products_rich:v1',
        )

    def test_empty_result_is_not_cached(self):
        from recommendations import tasks

        with patch('users.services.shopify.ShopifyService') as MockService, \
             patch.object(tasks, 'cache') as mock_cache:
            instance = MockService.return_value
            instance.get_active_products.return_value = []
            instance.get_active_products_rich.return_value = []

            tasks.refresh_random_beer_products()

        rich_calls = [
            c for c in mock_cache.set.call_args_list
            if c.args[0] == tasks.RICH_PRODUCT_CACHE_KEY
        ]
        self.assertEqual(rich_calls, [])

    def test_rich_fetch_exception_does_not_break_lean_warm(self):
        from recommendations import tasks

        lean_products = [{'id': 1}]
        with patch('users.services.shopify.ShopifyService') as MockService, \
             patch.object(tasks, 'cache') as mock_cache:
            instance = MockService.return_value
            instance.get_active_products.return_value = lean_products
            instance.get_active_products_rich.side_effect = RuntimeError('boom')

            result = tasks.refresh_random_beer_products()

        from recommendations.views import PRODUCT_CACHE_KEY, PRODUCT_CACHE_TTL

        lean_calls = [
            c for c in mock_cache.set.call_args_list
            if c.args[0] == PRODUCT_CACHE_KEY
        ]
        self.assertEqual(len(lean_calls), 1)
        self.assertEqual(lean_calls[0].args[1], lean_products)
        self.assertEqual(lean_calls[0].args[2], PRODUCT_CACHE_TTL)
        self.assertEqual(result['rich_products'], 0)

        rich_calls = [
            c for c in mock_cache.set.call_args_list
            if c.args[0] == tasks.RICH_PRODUCT_CACHE_KEY
        ]
        self.assertEqual(rich_calls, [])
