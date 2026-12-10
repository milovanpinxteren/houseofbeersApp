"""
Tests for the client event endpoint: only whitelisted event types are
accepted, metadata is sanitized, and auth is required.

Plus the "Signup Sources" block on the analytics dashboard.
"""

import re
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from .models import UsageEvent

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
