"""
Tests for the weekly pickup-poll feature:
- the service API (/api/service/fulfillment/pickup-poll/upsert/)
- the Wednesday-noon task (fulfillment.tasks.send_pickup_poll)

Uses the real send_notification (like PickupReminderTest in tests.py):
without VAPID keys or push subscriptions the push channel is skipped, but
the NotificationDelivery outbox row - the thing these tests actually
check - is still written.
"""
import hashlib
import hmac
import json
from contextlib import ExitStack
from datetime import date, datetime, time
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from fulfillment.models import PickupClosure, PickupPollAudience, PickupRSVP, PickupSchedule
from fulfillment.services.poll import PickupPollError, upsert_poll_audience
from fulfillment.tasks import send_pickup_poll

User = get_user_model()

SECRET = 'test-secret'

# A Wednesday at noon. Friday 2026-09-18 and Saturday 2026-09-19 are "this
# weekend" (both fall on or before the end of this calendar week).
WEDNESDAY_NOON = datetime(2026, 9, 16, 12, 0)
WEDNESDAY_BEFORE_NOON = datetime(2026, 9, 16, 11, 59)
TUESDAY_NOON = datetime(2026, 9, 15, 12, 0)

ISO_WEEK = '{}-W{:02d}'.format(*WEDNESDAY_NOON.date().isocalendar()[:2])


def sign(body: bytes, secret: str = SECRET) -> str:
    return 'sha256=' + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def freeze_both(dt):
    """Freeze both _local_now helpers the task touches: its own gate, and
    the one get_offered_days() reads internally."""
    stack = ExitStack()
    stack.enter_context(patch('fulfillment.tasks._local_now', return_value=dt))
    stack.enter_context(patch('fulfillment.views._local_now', return_value=dt))
    return stack


class UpsertPollAudienceServiceTest(TestCase):
    """upsert_poll_audience() validation + upsert semantics."""

    def test_create(self):
        record, created = upsert_poll_audience(
            {'iso_week': ISO_WEEK, 'shopify_customer_ids': [111, 222]}
        )
        self.assertTrue(created)
        self.assertEqual(record.iso_week, ISO_WEEK)
        self.assertEqual(record.shopify_customer_ids, [111, 222])

    def test_repush_replaces_the_list(self):
        upsert_poll_audience({'iso_week': ISO_WEEK, 'shopify_customer_ids': [111]})
        record, created = upsert_poll_audience(
            {'iso_week': ISO_WEEK, 'shopify_customer_ids': [333, 444, 555]}
        )
        self.assertFalse(created)
        self.assertEqual(PickupPollAudience.objects.count(), 1)
        self.assertEqual(record.shopify_customer_ids, [333, 444, 555])

    def test_validation_errors(self):
        for bad in [
            {'iso_week': 'nonsense', 'shopify_customer_ids': []},
            {'iso_week': '2026-51', 'shopify_customer_ids': []},
            {'iso_week': ISO_WEEK, 'shopify_customer_ids': 'not-a-list'},
            {'iso_week': ISO_WEEK, 'shopify_customer_ids': [111, '222']},
            {'iso_week': ISO_WEEK, 'shopify_customer_ids': [111, True]},
            {'shopify_customer_ids': [111]},
        ]:
            with self.assertRaises(PickupPollError):
                upsert_poll_audience(bad)
        self.assertEqual(PickupPollAudience.objects.count(), 0)


@override_settings(SERVICE_API_HMAC_SECRET=SECRET)
class PickupPollServiceApiTest(TestCase):
    """HTTP layer: HMAC auth + the upsert endpoint."""

    URL = '/api/service/fulfillment/pickup-poll/upsert/'

    def _post(self, data, secret=SECRET, signature=None):
        body = json.dumps(data).encode()
        return self.client.post(
            self.URL, data=body, content_type='application/json',
            **{'HTTP_X_SIGNATURE': signature or sign(body, secret)},
        )

    def test_valid_signature_creates_201(self):
        response = self._post(
            {'iso_week': ISO_WEEK, 'shopify_customer_ids': [111, 222]}
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(
            response.json(), {'status': 'created', 'count': 2},
        )
        self.assertEqual(PickupPollAudience.objects.count(), 1)

    def test_repush_is_idempotent_and_updates_200(self):
        self._post({'iso_week': ISO_WEEK, 'shopify_customer_ids': [111]})
        response = self._post(
            {'iso_week': ISO_WEEK, 'shopify_customer_ids': [111, 222, 333]}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(), {'status': 'updated', 'count': 3},
        )
        self.assertEqual(PickupPollAudience.objects.count(), 1)
        audience = PickupPollAudience.objects.get(iso_week=ISO_WEEK)
        self.assertEqual(audience.shopify_customer_ids, [111, 222, 333])

    def test_bad_signature_rejected(self):
        response = self._post(
            {'iso_week': ISO_WEEK, 'shopify_customer_ids': [111]},
            signature='sha256=deadbeef',
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(PickupPollAudience.objects.count(), 0)

    @override_settings(SERVICE_API_HMAC_SECRET='')
    def test_unset_secret_disables_api(self):
        response = self._post(
            {'iso_week': ISO_WEEK, 'shopify_customer_ids': [111]}
        )
        self.assertEqual(response.status_code, 503)

    def test_invalid_payload_is_400_never_500(self):
        for bad in [
            {'iso_week': 'nope', 'shopify_customer_ids': []},
            {'iso_week': ISO_WEEK, 'shopify_customer_ids': 'nope'},
            {'iso_week': ISO_WEEK, 'shopify_customer_ids': [1, 'x']},
        ]:
            response = self._post(bad)
            self.assertEqual(response.status_code, 400)
            self.assertIn('error', response.json())

    def test_get_not_allowed(self):
        response = self.client.get(self.URL)
        self.assertEqual(response.status_code, 405)


class PickupPollTaskTest(TestCase):
    """send_pickup_poll: the Wednesday-noon gate, audience resolution,
    RSVP skip, dedupe, and the closed-weekend/no-audience no-ops."""

    def setUp(self):
        PickupSchedule.objects.all().delete()
        self.friday = PickupSchedule.objects.create(
            weekday=4, open_time=time(10, 0), close_time=time(20, 0),
        )
        self.saturday = PickupSchedule.objects.create(
            weekday=5, open_time=time(10, 0), close_time=time(17, 0),
        )
        self.user = User.objects.create_user(
            username='piet', email='piet@example.com', password='x',
        )
        self.user.shopify_customer_id = '111'
        self.user.save()
        self.other = User.objects.create_user(
            username='joke', email='joke@example.com', password='x',
        )
        self.other.shopify_customer_id = '222'
        self.other.save()

    def push_audience(self, ids, iso_week=ISO_WEEK):
        return PickupPollAudience.objects.create(
            iso_week=iso_week, shopify_customer_ids=ids,
        )

    def deliveries(self):
        from notifications.models import NotificationDelivery
        return NotificationDelivery.objects.filter(
            dedupe_key__startswith='pickup:poll:',
        )

    def test_not_wednesday_is_a_noop(self):
        self.push_audience([111])
        with freeze_both(TUESDAY_NOON):
            result = send_pickup_poll()
        self.assertEqual(result, {'skipped': 'not Wednesday noon'})
        self.assertEqual(self.deliveries().count(), 0)

    def test_before_noon_on_wednesday_is_a_noop(self):
        self.push_audience([111])
        with freeze_both(WEDNESDAY_BEFORE_NOON):
            result = send_pickup_poll()
        self.assertEqual(result, {'skipped': 'not Wednesday noon'})
        self.assertEqual(self.deliveries().count(), 0)

    def test_no_audience_is_a_noop(self):
        with freeze_both(WEDNESDAY_NOON):
            result = send_pickup_poll()
        self.assertEqual(result, {'skipped': 'no audience for this week'})
        self.assertEqual(self.deliveries().count(), 0)

    def test_all_weekend_days_closed_is_a_noop(self):
        self.push_audience([111, 222])
        PickupClosure.objects.create(date=date(2026, 9, 18))
        PickupClosure.objects.create(date=date(2026, 9, 19))
        with freeze_both(WEDNESDAY_NOON):
            result = send_pickup_poll()
        self.assertEqual(result, {'skipped': 'no offered days this weekend'})
        self.assertEqual(self.deliveries().count(), 0)

    def test_sends_to_matched_user(self):
        self.push_audience([111])
        with freeze_both(WEDNESDAY_NOON):
            result = send_pickup_poll()
        self.assertEqual(result['sent'], 1)
        self.assertEqual(result['skipped_rsvp'], 0)
        self.assertEqual(result['skipped_dedupe'], 0)
        self.assertEqual(result['unmatched_ids'], 0)

        delivery = self.deliveries().get()
        self.assertEqual(delivery.user, self.user)
        self.assertEqual(delivery.kind, 'announcement')
        self.assertEqual(delivery.title, 'Afhalen dit weekend?')
        self.assertEqual(
            delivery.body,
            'Geef door of en wanneer je je bestelling komt ophalen. '
            'Dat helpt ons met inpakken.',
        )
        self.assertEqual(delivery.data['url'], '/pickup')
        self.assertEqual(
            delivery.dedupe_key, f'pickup:poll:{self.user.id}:{ISO_WEEK}',
        )
        self.assertEqual(delivery.email_policy, 'never')
        self.assertEqual(delivery.email_status, 'skipped')
        self.assertIsNotNone(delivery.sent_at)

    def test_rsvp_holder_is_skipped(self):
        self.push_audience([111])
        PickupRSVP.objects.create(user=self.user, date=date(2026, 9, 18))
        with freeze_both(WEDNESDAY_NOON):
            result = send_pickup_poll()
        self.assertEqual(result['sent'], 0)
        self.assertEqual(result['skipped_rsvp'], 1)
        self.assertEqual(self.deliveries().count(), 0)

    def test_cancelled_rsvp_does_not_skip(self):
        self.push_audience([111])
        PickupRSVP.objects.create(
            user=self.user, date=date(2026, 9, 18), status='cancelled',
        )
        with freeze_both(WEDNESDAY_NOON):
            result = send_pickup_poll()
        self.assertEqual(result['sent'], 1)
        self.assertEqual(result['skipped_rsvp'], 0)

    def test_rsvp_for_next_weekend_does_not_skip(self):
        # An RSVP for a weekend further out is not "this weekend".
        self.push_audience([111])
        PickupRSVP.objects.create(user=self.user, date=date(2026, 9, 25))
        with freeze_both(WEDNESDAY_NOON):
            result = send_pickup_poll()
        self.assertEqual(result['sent'], 1)
        self.assertEqual(result['skipped_rsvp'], 0)

    def test_second_run_same_week_sends_nothing(self):
        self.push_audience([111])
        with freeze_both(WEDNESDAY_NOON):
            send_pickup_poll()
            result = send_pickup_poll()
        self.assertEqual(result['sent'], 0)
        self.assertEqual(result['skipped_dedupe'], 1)
        self.assertEqual(self.deliveries().count(), 1)

    def test_unmatched_customer_id_counted_not_crashing(self):
        self.push_audience([111, 999999999])
        with freeze_both(WEDNESDAY_NOON):
            result = send_pickup_poll()
        self.assertEqual(result['sent'], 1)
        self.assertEqual(result['unmatched_ids'], 1)
        self.assertEqual(self.deliveries().count(), 1)

    def test_each_matched_user_gets_their_own_send(self):
        self.push_audience([111, 222])
        with freeze_both(WEDNESDAY_NOON):
            result = send_pickup_poll()
        self.assertEqual(result['sent'], 2)
        self.assertEqual(
            set(self.deliveries().values_list('user__email', flat=True)),
            {'piet@example.com', 'joke@example.com'},
        )

    def test_wrong_week_audience_is_ignored(self):
        # Pushed for a different (future) week - not this run's iso_week.
        self.push_audience([111], iso_week='2026-W99')
        with freeze_both(WEDNESDAY_NOON):
            result = send_pickup_poll()
        self.assertEqual(result, {'skipped': 'no audience for this week'})
