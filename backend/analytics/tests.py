"""
Tests for the client event endpoint: only whitelisted event types are
accepted, metadata is sanitized, and auth is required.

Plus the "Signup Sources" block on the analytics dashboard.
"""

import re
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from .models import AttributedOrder, UsageEvent

User = get_user_model()


class ClientEventTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username='test@example.com',
            email='test@example.com',
            password='test1234',
        )
        self.client.force_authenticate(self.user)

    def test_screen_view_is_recorded(self):
        response = self.client.post('/api/analytics/event/', {
            'event_type': 'screen_view',
            'metadata': {'screen': '/ontdek'},
        }, format='json')
        self.assertEqual(response.status_code, 200)
        event = UsageEvent.objects.get()
        self.assertEqual(event.event_type, 'screen_view')
        self.assertEqual(event.user, self.user)
        self.assertEqual(event.metadata['screen'], '/ontdek')

    def test_unknown_event_type_rejected(self):
        response = self.client.post('/api/analytics/event/', {
            'event_type': 'login',  # server-side event, not client-reportable
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(UsageEvent.objects.count(), 0)

    def test_oversized_metadata_is_clamped(self):
        response = self.client.post('/api/analytics/event/', {
            'event_type': 'app_shop_checkout',
            'metadata': {f'key{i}': 'x' * 500 for i in range(25)},
        }, format='json')
        self.assertEqual(response.status_code, 200)
        event = UsageEvent.objects.get()
        self.assertLessEqual(len(event.metadata), 10)
        for value in event.metadata.values():
            self.assertLessEqual(len(value), 200)

    def test_requires_authentication(self):
        self.client.force_authenticate(None)
        response = self.client.post('/api/analytics/event/', {
            'event_type': 'screen_view',
        }, format='json')
        self.assertEqual(response.status_code, 401)
        self.assertEqual(UsageEvent.objects.count(), 0)


# --- Every track() literal must be a valid, length-safe EVENT_TYPES choice ---
#
# On Postgres, `UsageEvent.objects.create(event_type=<too long>)` raises
# DataError; tracker.track() swallows that exception, so the event just
# vanishes with only a log line. ('community_group_message_reaction' was 32
# chars against a 30-char column until this was fixed.) This scans every .py
# file under BASE_DIR for literal `track('...')` call sites and checks each
# literal against the model, so a new call site with an unregistered or
# over-long event type fails CI instead of failing silently in production.

TRACK_CALL_RE = re.compile(r"track\(\s*['\"]([a-zA-Z0-9_]+)['\"]")

# `track()` is defined here, not called with a literal — skip it so the scan
# doesn't trip over its own signature.
EXCLUDED_FILENAMES = {'tracker.py'}
EXCLUDED_DIR_NAMES = {'venv', 'migrations', 'node_modules', '__pycache__', '.git'}


def _iter_tracked_literals():
    base = Path(settings.BASE_DIR)
    for path in base.rglob('*.py'):
        if path.name in EXCLUDED_FILENAMES:
            continue
        if any(part in EXCLUDED_DIR_NAMES for part in path.parts):
            continue
        text = path.read_text(encoding='utf-8')
        for match in TRACK_CALL_RE.finditer(text):
            yield match.group(1), path


class TrackedEventTypesTests(SimpleTestCase):
    def test_every_tracked_literal_is_a_registered_choice_within_field_length(self):
        max_length = UsageEvent._meta.get_field('event_type').max_length
        valid_choices = dict(UsageEvent.EVENT_TYPES)
        found = list(_iter_tracked_literals())

        # If this trips, the scan regex/excludes are broken, not the codebase.
        self.assertTrue(found, 'No track() call sites found — scan is broken')

        for literal, path in found:
            self.assertIn(
                literal, valid_choices,
                f"{literal!r} (used in {path}) is not a UsageEvent.EVENT_TYPES choice",
            )
            self.assertLessEqual(
                len(literal), max_length,
                f"{literal!r} (used in {path}) is longer than "
                f"event_type's max_length={max_length}",
            )


# --- Order-revenue attribution (analytics.tasks.scan_attributed_orders) ---

def _rest_order(order_id, source, total='12.50', name='#1001', created_at=None,
                 email='buyer@example.com'):
    """A minimal Shopify REST order resource, shaped like what
    ShopifyService.get_shop_orders_in_window() returns."""
    note_attributes = [{'name': 'source', 'value': source}] if source else []
    return {
        'id': order_id,
        'name': name,
        'total_price': total,
        'created_at': (created_at or timezone.now()).isoformat(),
        'email': email,
        'note_attributes': note_attributes,
    }


class ScanAttributedOrdersTests(TestCase):

    @patch('users.services.shopify.ShopifyService')
    def test_matches_only_app_and_web_prefixed_sources(self, MockService):
        from .tasks import scan_attributed_orders

        MockService.return_value.get_shop_orders_in_window.return_value = [
            _rest_order(1, 'web-bierhoppen'),
            _rest_order(2, 'app-bierhoppen'),
            _rest_order(3, 'app-shop'),       # future-proofed: any app-/web- prefix counts
            _rest_order(4, 'random-other'),   # not ours
            _rest_order(5, None),             # no source attribute at all
        ]
        matched = scan_attributed_orders()

        self.assertEqual(matched, 3)
        self.assertEqual(
            set(AttributedOrder.objects.values_list('shopify_order_id', flat=True)),
            {'1', '2', '3'},
        )
        self.assertEqual(
            AttributedOrder.objects.get(shopify_order_id='1').source, 'web-bierhoppen',
        )

    @patch('users.services.shopify.ShopifyService')
    def test_upsert_is_idempotent_and_refreshes_fields(self, MockService):
        from .tasks import scan_attributed_orders

        MockService.return_value.get_shop_orders_in_window.return_value = [
            _rest_order(1, 'web-bierhoppen', total='10.00'),
        ]
        scan_attributed_orders()

        MockService.return_value.get_shop_orders_in_window.return_value = [
            _rest_order(1, 'web-bierhoppen', total='20.00'),
        ]
        scan_attributed_orders()

        self.assertEqual(AttributedOrder.objects.count(), 1)
        self.assertEqual(AttributedOrder.objects.get().total, Decimal('20.00'))

    @patch('users.services.shopify.ShopifyService')
    def test_shopify_failure_propagates_rather_than_hiding_the_gap(self, MockService):
        from .tasks import scan_attributed_orders

        MockService.return_value.get_shop_orders_in_window.side_effect = RuntimeError('boom')
        with self.assertRaises(RuntimeError):
            scan_attributed_orders()
        self.assertFalse(AttributedOrder.objects.exists())


# --- Bierhoppen section on the analytics dashboard ---

@override_settings(STORAGES={
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
})
class DashboardBierhoppenSectionTests(TestCase):

    def setUp(self):
        self.staff = User.objects.create_user(
            username='staff@houseofbeers.nl', email='staff@houseofbeers.nl',
            password='SuperSecret123!', is_staff=True,
        )
        self.client.force_login(self.staff)

    def test_dashboard_renders_with_bierhoppen_context(self):
        response = self.client.get(reverse('admin:analytics_dashboard'))
        self.assertEqual(response.status_code, 200)
        for key in (
            'bierhoppen_decks_dealt', 'bierhoppen_decks_completed',
            'bierhoppen_completion_pct', 'bierhoppen_likes',
            'bierhoppen_dislikes', 'bierhoppen_skips', 'bierhoppen_swipes_total',
            'bierhoppen_guest_funnel', 'bierhoppen_campaign_rows',
            'bierhoppen_web_revenue', 'bierhoppen_app_revenue',
            'bierhoppen_combined_revenue', 'attribution_never_ran',
        ):
            self.assertIn(key, response.context)
