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


def _variant(legacy_id='1001', price='5.00', qty=10, policy='DENY', tracked=True,
             requires_shipping=True):
    """
    requires_shipping=None omits the `requiresShipping` field entirely, to
    simulate a parser-robustness scenario (field missing from the response)
    distinct from Shopify explicitly sending `false`.
    """
    inventory_item = {'tracked': tracked}
    if requires_shipping is not None:
        inventory_item['requiresShipping'] = requires_shipping
    return {
        'node': {
            'id': f'gid://shopify/ProductVariant/{legacy_id}',
            'legacyResourceId': legacy_id,
            'price': price,
            'inventoryQuantity': qty,
            'inventoryPolicy': policy,
            'inventoryItem': inventory_item,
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
    'variant_id', 'image_url', 'image_urls', 'handle', 'product_url',
    'created_at', 'abv', 'untappd_rating', 'untappd_checkins', 'untappd_url',
    'country', 'volume', 'description', 'description_items', 'inventory',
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
        self.assertEqual(parsed['image_urls'], ['https://cdn.shopify.com/img.jpg'])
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

    def test_description_under_cap_untouched(self):
        """Up to 1200 chars passes through whole — the ⓘ overlay shows the
        full description, a mid-sentence cut there reads as a bug."""
        from users.services.shopify import ShopifyService

        long_desc = 'B' * 1100
        node = _product_node(description=long_desc)
        parsed = ShopifyService._parse_rich_product(node)
        self.assertEqual(parsed['description'], 'B' * 1100)

    def test_overlong_description_cut_at_sentence_end(self):
        from users.services.shopify import ShopifyService

        long_desc = ('Een zin. ' * 200).strip()  # ~1800 chars of sentences
        node = _product_node(description=long_desc)
        parsed = ShopifyService._parse_rich_product(node)
        self.assertLessEqual(len(parsed['description']), 1200)
        self.assertTrue(parsed['description'].endswith('.'))
        self.assertFalse(parsed['description'].endswith('...'))

    def test_overlong_description_without_sentences_gets_ellipsis(self):
        from users.services.shopify import ShopifyService

        node = _product_node(description='B' * 1500)
        parsed = ShopifyService._parse_rich_product(node)
        self.assertEqual(parsed['description'], 'B' * 1200 + '...')

    def test_description_items_parsed_from_ul(self):
        from users.services.shopify import ShopifyService

        node = _product_node(description='proza')
        node['descriptionHtml'] = (
            '<p>proza</p><ul><li>Alcoholpercentage: <strong>10%</strong></li>'
            '<li>Volume: 33 cl</li><li>  Land:   Belgie </li></ul>'
        )
        parsed = ShopifyService._parse_rich_product(node)
        self.assertEqual(parsed['description_items'], [
            'Alcoholpercentage: 10%', 'Volume: 33 cl', 'Land: Belgie',
        ])

    def test_description_items_empty_without_list(self):
        from users.services.shopify import ShopifyService

        node = _product_node(description='alleen proza')
        node['descriptionHtml'] = '<p>alleen proza</p>'
        parsed = ShopifyService._parse_rich_product(node)
        self.assertEqual(parsed['description_items'], [])

    def test_description_items_capped_at_twelve(self):
        from users.services.shopify import ShopifyService

        node = _product_node(description='x')
        node['descriptionHtml'] = '<ul>' + ''.join(
            f'<li>Item {i}</li>' for i in range(20)
        ) + '</ul>'
        parsed = ShopifyService._parse_rich_product(node)
        self.assertEqual(len(parsed['description_items']), 12)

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
        self.assertEqual(parsed['image_urls'], [])

    def test_image_urls_featured_first_then_others_deduped_and_capped(self):
        from users.services.shopify import ShopifyService

        node = _product_node(images={'edges': [
            {'node': {'url': 'https://cdn.shopify.com/img.jpg'}},  # dup of featured
            {'node': {'url': 'https://cdn.shopify.com/img2.jpg'}},
            {'node': {'url': 'https://cdn.shopify.com/img3.jpg'}},
            {'node': {'url': 'https://cdn.shopify.com/img4.jpg'}},
            {'node': {'url': 'https://cdn.shopify.com/img5.jpg'}},
            {'node': {'url': 'https://cdn.shopify.com/img6.jpg'}},  # beyond the cap of 5
        ]})
        parsed = ShopifyService._parse_rich_product(node)
        self.assertEqual(parsed['image_urls'], [
            'https://cdn.shopify.com/img.jpg',
            'https://cdn.shopify.com/img2.jpg',
            'https://cdn.shopify.com/img3.jpg',
            'https://cdn.shopify.com/img4.jpg',
            'https://cdn.shopify.com/img5.jpg',
        ])

    def test_image_urls_without_images_connection_falls_back_to_featured_only(self):
        from users.services.shopify import ShopifyService

        node = _product_node()  # no `images` override
        parsed = ShopifyService._parse_rich_product(node)
        self.assertEqual(parsed['image_urls'], ['https://cdn.shopify.com/img.jpg'])

    def test_vendor_uses_merk_metafield_over_shopify_vendor(self):
        """vendor is usually the shop itself; custom.merk is the real brewery."""
        from users.services.shopify import ShopifyService

        metafields = _default_metafields() + [_metafield('merk', 'Brouwerij De Leckere')]
        node = _product_node(metafields=metafields, vendor='House Of Beers')

        parsed = ShopifyService._parse_rich_product(node)
        self.assertEqual(parsed['vendor'], 'Brouwerij De Leckere')

    def test_vendor_falls_back_to_shopify_vendor_when_merk_blank(self):
        from users.services.shopify import ShopifyService

        metafields = _default_metafields() + [_metafield('merk', '')]
        node = _product_node(metafields=metafields, vendor='House Of Beers')

        parsed = ShopifyService._parse_rich_product(node)
        self.assertEqual(parsed['vendor'], 'House Of Beers')

    def test_vendor_falls_back_to_shopify_vendor_without_merk_metafield(self):
        from users.services.shopify import ShopifyService

        node = _product_node(vendor='House Of Beers')  # default metafields, no merk
        parsed = ShopifyService._parse_rich_product(node)
        self.assertEqual(parsed['vendor'], 'House Of Beers')


class RichProductDescriptionBoilerplateTests(TestCase):
    """
    _strip_productdetails_boilerplate() via _parse_rich_product(): generated
    "Productdetails: ..." header blocks duplicate data already shown as
    chips (abv/volume/untappd rating) and must not eat the description's
    300-char budget or stand in for real prose.
    """

    def test_boilerplate_only_description_becomes_empty_string(self):
        from users.services.shopify import ShopifyService

        node = _product_node(
            description='Productdetails: Alcoholpercentage: 12% Volume: 75 CL '
                        'Untappd Score: 4.15'
        )
        parsed = ShopifyService._parse_rich_product(node)
        self.assertEqual(parsed['description'], '')

    def test_boilerplate_prefix_is_stripped_leaving_the_prose(self):
        from users.services.shopify import ShopifyService

        node = _product_node(
            description='Productdetails: Alcoholpercentage: 12% Volume: 75 CL '
                        'Untappd Score: 4.15 Heerlijk fruitig bier met '
                        'tropische tonen.'
        )
        parsed = ShopifyService._parse_rich_product(node)
        self.assertEqual(
            parsed['description'],
            'Heerlijk fruitig bier met tropische tonen.',
        )

    def test_prose_only_description_is_untouched(self):
        from users.services.shopify import ShopifyService

        node = _product_node(
            description='Een stevige tripel met kruidige gist en honingzoete afdronk.'
        )
        parsed = ShopifyService._parse_rich_product(node)
        self.assertEqual(
            parsed['description'],
            'Een stevige tripel met kruidige gist en honingzoete afdronk.',
        )

    def test_boilerplate_with_ibu_and_land_segments_also_strips_cleanly(self):
        from users.services.shopify import ShopifyService

        node = _product_node(
            description='Productdetails: Alcoholpercentage: 6.5% Volume: 33cl '
                        'IBU: 45 Land: Nederland Untappd Score: 4.0 Fris en hoppig.'
        )
        parsed = ShopifyService._parse_rich_product(node)
        self.assertEqual(parsed['description'], 'Fris en hoppig.')

    def test_non_productdetails_prefix_is_conservative_and_unchanged(self):
        """Text that merely contains a colon early on must not be touched."""
        from users.services.shopify import ShopifyService

        node = _product_node(
            description='Let op: dit bier is tijdelijk beperkt verkrijgbaar.'
        )
        parsed = ShopifyService._parse_rich_product(node)
        self.assertEqual(
            parsed['description'],
            'Let op: dit bier is tijdelijk beperkt verkrijgbaar.',
        )

    def test_boilerplate_strip_happens_before_the_truncation(self):
        """The boilerplate must not eat the cap's budget: with the prefix
        stripped first, prose that fits the 1200-char cap stays whole."""
        from users.services.shopify import ShopifyService

        prose = 'B' * 1150
        node = _product_node(
            description=f'Productdetails: Untappd Score: 4.15 {prose}'
        )
        parsed = ShopifyService._parse_rich_product(node)
        self.assertEqual(parsed['description'], 'B' * 1150)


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

    def test_event_product_with_requires_shipping_false_is_excluded(self):
        """
        Structural filter: events/tastings/diner tickets and Fee lines all
        set requiresShipping false on their (only) variant — live catalog
        check 2026-12-14 found all 22 non-shipping active products are
        exactly this. A purchasable-but-non-shipping variant must not make
        the product swipeable.
        """
        from users.services.shopify import ShopifyService

        variants = [_variant(qty=5, policy='CONTINUE', tracked=True, requires_shipping=False)]
        node = _product_node(variants=variants)

        self.assertIsNone(ShopifyService._parse_rich_product(node))

    def test_normal_beer_with_requires_shipping_true_is_unaffected(self):
        from users.services.shopify import ShopifyService

        variants = [_variant(qty=5, policy='DENY', tracked=True, requires_shipping=True)]
        node = _product_node(variants=variants)

        self.assertIsNotNone(ShopifyService._parse_rich_product(node))

    def test_missing_requires_shipping_field_is_treated_as_shippable(self):
        """A parse-robust default must never nuke the catalog if the field is absent."""
        from users.services.shopify import ShopifyService

        variants = [_variant(qty=5, policy='DENY', tracked=True, requires_shipping=None)]
        node = _product_node(variants=variants)

        self.assertIsNotNone(ShopifyService._parse_rich_product(node))

    def test_only_shipping_variant_is_skipped_in_favor_of_a_later_one(self):
        """Purchasable-but-non-shipping is skipped; the next good variant wins."""
        from users.services.shopify import ShopifyService

        variants = [
            _variant(legacy_id='1001', price='9.99', qty=5, policy='DENY',
                     tracked=True, requires_shipping=False),
            _variant(legacy_id='1002', price='5.00', qty=3, policy='DENY',
                     tracked=True, requires_shipping=True),
        ]
        node = _product_node(variants=variants)

        parsed = ShopifyService._parse_rich_product(node)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed['variant_id'], '1002')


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
        with patch('users.services.shopify.RICH_WALK_RETRY_SLEEPS', ()), \
                patch.object(service, '_graphql_request', return_value=None):
            products = service.get_active_products_rich()
        self.assertEqual(products, [])

    def test_throttled_page_is_retried_and_the_walk_completes(self):
        """
        A throttled page must be RETRIED (after a bucket-refill pause), not
        abort the walk — observed in prod 2026-12-14: the walk drains the
        leaky bucket faster than it refills, so without retries a complete
        walk was impossible. Sleeps patched to zero-delay single retry.
        """
        service = _service()
        page1 = {
            'products': {
                'pageInfo': {'hasNextPage': True, 'endCursor': 'cursor-1'},
                'edges': [{'node': _product_node(
                    legacyResourceId='111', handle='beer-one',
                )}],
            }
        }
        page2 = {
            'products': {
                'pageInfo': {'hasNextPage': False, 'endCursor': None},
                'edges': [{'node': _product_node(
                    legacyResourceId='222', handle='beer-two',
                )}],
            }
        }
        with patch('users.services.shopify.RICH_WALK_RETRY_SLEEPS', (0,)), \
                patch.object(service, '_graphql_request') as mock_gql:
            # Page 2 is throttled once (None), then succeeds on the retry.
            mock_gql.side_effect = [page1, None, page2]
            products = service.get_active_products_rich()
        self.assertEqual(mock_gql.call_count, 3)
        self.assertEqual([p['handle'] for p in products], ['beer-one', 'beer-two'])

    def test_mid_pagination_failure_discards_the_partial_catalog(self):
        """
        A THROTTLED/error response on, say, page 3 must not make a 2-page
        PARTIAL catalog look like a complete one to callers that cache it.
        """
        service = _service()

        page1 = {
            'products': {
                'pageInfo': {'hasNextPage': True, 'endCursor': 'cursor-1'},
                'edges': [{'node': _product_node(
                    legacyResourceId='111', handle='beer-one',
                )}],
            }
        }
        page2 = {
            'products': {
                'pageInfo': {'hasNextPage': True, 'endCursor': 'cursor-2'},
                'edges': [{'node': _product_node(
                    legacyResourceId='222', handle='beer-two',
                )}],
            }
        }

        with patch('users.services.shopify.RICH_WALK_RETRY_SLEEPS', ()), \
                patch.object(service, '_graphql_request') as mock_gql:
            # Two good pages accumulate 2 products, then the 3rd request
            # fails (Shopify THROTTLED, timeout, etc.) — simulated as None,
            # the same falsy-return contract _graphql_request uses for any
            # failure. Retries disabled here: with every attempt failing,
            # the walk must still discard the partial catalog.
            mock_gql.side_effect = [page1, page2, None]
            products = service.get_active_products_rich()

        self.assertEqual(mock_gql.call_count, 3)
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
