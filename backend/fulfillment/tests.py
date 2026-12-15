"""Tests for the pickup RSVP feature: day generation, RSVP/cancel flows,
the direct Shopify metafield sync, and the sync task."""
import json
from datetime import date, datetime, time, timedelta
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from fulfillment.models import (
    PickupActionLog, PickupClosure, PickupOpening, PickupRSVP, PickupSchedule,
)
from fulfillment.services import shopify_sync
from fulfillment.tasks import sync_pickup_action
from fulfillment.views import get_offered_days
from users.services.shopify import ShopifyService

User = get_user_model()

# A Wednesday morning. With a Friday + Saturday schedule the next 21 days
# (Sep 16 - Oct 6) offer Fri 18, Sat 19, Fri 25, Sat 26, Fri Oct 2, Sat Oct 3.
WEDNESDAY_9AM = datetime(2026, 9, 16, 9, 0)


def freeze_now(dt):
    return patch('fulfillment.views._local_now', return_value=dt)


class PickupBaseTest(TestCase):

    def setUp(self):
        # The seed migration adds Friday/Saturday; wipe and recreate so the
        # tests own the schedule explicitly.
        PickupSchedule.objects.all().delete()
        self.friday = PickupSchedule.objects.create(
            weekday=4, open_time=time(10, 0), close_time=time(20, 0),
        )
        self.saturday = PickupSchedule.objects.create(
            weekday=5, open_time=time(10, 0), close_time=time(17, 0),
        )
        self.user = User.objects.create_user(
            username='piet', email='piet@example.com', password='x',
            first_name='Piet', last_name='Bier',
        )
        self.user.shopify_customer_id = '123456789'
        self.user.save()
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)


class OfferedDaysTest(PickupBaseTest):

    def test_offers_schedule_days_within_21_days(self):
        with freeze_now(WEDNESDAY_9AM):
            days = [d['date'] for d in get_offered_days()]
        self.assertEqual(days, [
            date(2026, 9, 18), date(2026, 9, 19),
            date(2026, 9, 25), date(2026, 9, 26),
            date(2026, 10, 2), date(2026, 10, 3),
        ])

    def test_inactive_schedule_is_ignored(self):
        self.saturday.active = False
        self.saturday.save()
        with freeze_now(WEDNESDAY_9AM):
            days = [d['date'] for d in get_offered_days()]
        self.assertEqual(
            days, [date(2026, 9, 18), date(2026, 9, 25), date(2026, 10, 2)]
        )

    def test_closure_removes_the_date(self):
        PickupClosure.objects.create(date=date(2026, 9, 19), reason='Feestdag')
        with freeze_now(WEDNESDAY_9AM):
            days = [d['date'] for d in get_offered_days()]
        self.assertNotIn(date(2026, 9, 19), days)
        self.assertIn(date(2026, 9, 26), days)

    def test_today_is_never_offered(self):
        # Friday 2026-09-18, early morning: the store will be open all day,
        # but same-day announcements give the warehouse no prep time.
        with freeze_now(datetime(2026, 9, 18, 8, 0)):
            days = [d['date'] for d in get_offered_days()]
        self.assertNotIn(date(2026, 9, 18), days)
        self.assertIn(date(2026, 9, 19), days)

    def test_tomorrow_offered_before_noon_cutoff(self):
        # Thursday 11:59 — Friday is still announceable.
        with freeze_now(datetime(2026, 9, 17, 11, 59)):
            days = [d['date'] for d in get_offered_days()]
        self.assertIn(date(2026, 9, 18), days)

    def test_tomorrow_dropped_at_noon_cutoff(self):
        # Thursday 12:00 — Friday is gone; Saturday (2 days out) remains.
        with freeze_now(datetime(2026, 9, 17, 12, 0)):
            days = [d['date'] for d in get_offered_days()]
        self.assertNotIn(date(2026, 9, 18), days)
        self.assertIn(date(2026, 9, 19), days)
        self.assertIn(date(2026, 9, 25), days)

    def test_days_endpoint_shape_and_rsvp_flag(self):
        PickupRSVP.objects.create(user=self.user, date=date(2026, 9, 19))
        with freeze_now(WEDNESDAY_9AM):
            data = self.client.get('/api/pickup/days/').json()
        self.assertEqual(data['days'][0], {
            'date': '2026-09-18', 'open_time': '10:00',
            'close_time': '20:00', 'rsvp': False, 'locked': False,
        })
        by_date = {d['date']: d for d in data['days']}
        self.assertTrue(by_date['2026-09-19']['rsvp'])
        self.assertEqual(by_date['2026-09-19']['close_time'], '17:00')

    def test_cancelled_rsvp_does_not_set_flag(self):
        PickupRSVP.objects.create(
            user=self.user, date=date(2026, 9, 19), status='cancelled',
        )
        with freeze_now(WEDNESDAY_9AM):
            data = self.client.get('/api/pickup/days/').json()
        by_date = {d['date']: d for d in data['days']}
        self.assertFalse(by_date['2026-09-19']['rsvp'])

    def test_requires_auth(self):
        self.client.force_authenticate(user=None)
        self.assertEqual(self.client.get('/api/pickup/days/').status_code, 401)


class ExtraOpeningDayTest(PickupBaseTest):
    """
    Dated openings outside the weekly schedule (PickupOpening).

    Built for 24 and 31 december 2026: Thursdays, 10:00-16:00, while the
    schedule only knows Friday and Saturday. Adding the weekday to
    PickupSchedule instead would have handed out every January Thursday as
    soon as the 21-day horizon reached them.
    """

    # A Thursday, comfortably inside the horizon from WEDNESDAY_9AM and
    # clear of the noon-the-day-before cutoff.
    THURSDAY = date(2026, 9, 24)

    def test_extra_opening_day_is_offered_with_its_own_hours(self):
        PickupOpening.objects.create(
            date=self.THURSDAY, open_time=time(10, 0), close_time=time(16, 0),
            reason='Kerstavond',
        )
        with freeze_now(WEDNESDAY_9AM):
            days = {d['date']: d for d in get_offered_days()}
        self.assertIn(self.THURSDAY, days)
        self.assertEqual(days[self.THURSDAY]['open_time'], time(10, 0))
        self.assertEqual(days[self.THURSDAY]['close_time'], time(16, 0))

    def test_only_that_date_opens_not_every_thursday(self):
        PickupOpening.objects.create(
            date=self.THURSDAY, open_time=time(10, 0), close_time=time(16, 0),
        )
        with freeze_now(WEDNESDAY_9AM):
            days = [d['date'] for d in get_offered_days()]
        other_thursdays = [
            d for d in days if d.weekday() == 3 and d != self.THURSDAY
        ]
        self.assertEqual(other_thursdays, [])

    def test_closure_on_the_same_date_wins(self):
        """One closure row cancels a planned opening without deleting it."""
        PickupOpening.objects.create(
            date=self.THURSDAY, open_time=time(10, 0), close_time=time(16, 0),
        )
        PickupClosure.objects.create(date=self.THURSDAY, reason='Toch dicht')
        with freeze_now(WEDNESDAY_9AM):
            days = [d['date'] for d in get_offered_days()]
        self.assertNotIn(self.THURSDAY, days)

    def test_no_openings_leaves_the_offer_exactly_as_before(self):
        """The new table is inert while empty — the whole safety argument."""
        with freeze_now(WEDNESDAY_9AM):
            days = [d['date'] for d in get_offered_days()]
        self.assertEqual(days, [
            date(2026, 9, 18), date(2026, 9, 19),
            date(2026, 9, 25), date(2026, 9, 26),
            date(2026, 10, 2), date(2026, 10, 3),
        ])

    def test_rsvp_can_be_made_on_an_extra_opening_day(self):
        PickupOpening.objects.create(
            date=self.THURSDAY, open_time=time(10, 0), close_time=time(16, 0),
        )
        with freeze_now(WEDNESDAY_9AM):
            response = self.client.post(
                '/api/pickup/rsvp/',
                {'date': self.THURSDAY.isoformat()}, format='json',
            )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(
            PickupRSVP.objects.filter(
                user=self.user, date=self.THURSDAY,
                status=PickupRSVP.STATUS_ACTIVE,
            ).exists()
        )


class LockedDaysTest(PickupBaseTest):
    """A member's confirmed choice stays visible (read-only, `locked`) after
    the cutoff drops the date from the offer, until the date has passed."""

    # Thursday 13:00 — past the noon cutoff, so Friday 18 Sep is no longer
    # offered, but an RSVP for it must stay visible.
    THURSDAY_AFTER_CUTOFF = datetime(2026, 9, 17, 13, 0)

    def get_days(self):
        return self.client.get('/api/pickup/days/').json()['days']

    def test_rsvp_stays_visible_locked_past_cutoff(self):
        PickupRSVP.objects.create(user=self.user, date=date(2026, 9, 18))
        with freeze_now(self.THURSDAY_AFTER_CUTOFF):
            days = self.get_days()
        by_date = {d['date']: d for d in days}
        self.assertEqual(by_date['2026-09-18'], {
            'date': '2026-09-18', 'open_time': '10:00',
            'close_time': '20:00', 'rsvp': True, 'locked': True,
        })
        # Date order holds: the locked Friday precedes the offered Saturday.
        self.assertEqual(
            [d['date'] for d in days[:2]], ['2026-09-18', '2026-09-19'],
        )

    def test_rsvp_still_visible_on_the_pickup_day_itself(self):
        PickupRSVP.objects.create(user=self.user, date=date(2026, 9, 18))
        with freeze_now(datetime(2026, 9, 18, 9, 0)):
            days = self.get_days()
        by_date = {d['date']: d for d in days}
        self.assertTrue(by_date['2026-09-18']['locked'])
        self.assertTrue(by_date['2026-09-18']['rsvp'])

    def test_rsvp_gone_the_day_after(self):
        PickupRSVP.objects.create(user=self.user, date=date(2026, 9, 18))
        with freeze_now(datetime(2026, 9, 19, 9, 0)):
            days = self.get_days()
        self.assertNotIn('2026-09-18', {d['date'] for d in days})

    def test_locked_day_still_not_rsvpable(self):
        # Locked means visible, never announceable: the POST validation
        # keeps rejecting a date past its cutoff.
        PickupRSVP.objects.create(user=self.user, date=date(2026, 9, 18))
        other = User.objects.create_user(
            username='joke', email='joke@example.com', password='x',
        )
        for user in [self.user, other]:
            self.client.force_authenticate(user=user)
            with freeze_now(self.THURSDAY_AFTER_CUTOFF):
                response = self.client.post(
                    '/api/pickup/rsvp/', {'date': '2026-09-18'}, format='json',
                )
            self.assertEqual(response.status_code, 400)

    def test_offered_days_report_locked_false(self):
        PickupRSVP.objects.create(user=self.user, date=date(2026, 9, 19))
        with freeze_now(WEDNESDAY_9AM):
            days = self.get_days()
        self.assertEqual(len(days), 6)
        self.assertTrue(all(d['locked'] is False for d in days))

    def test_cancelled_rsvp_never_appears_locked(self):
        PickupRSVP.objects.create(
            user=self.user, date=date(2026, 9, 18), status='cancelled',
        )
        with freeze_now(self.THURSDAY_AFTER_CUTOFF):
            days = self.get_days()
        self.assertNotIn('2026-09-18', {d['date'] for d in days})

    def test_locked_day_without_schedule_has_null_times(self):
        # Row created directly — the API would never offer a Sunday, but the
        # schedule can change (or deactivate) after an RSVP was made. The
        # UI must tolerate null times.
        PickupRSVP.objects.create(user=self.user, date=date(2026, 9, 20))
        with freeze_now(WEDNESDAY_9AM):
            days = self.get_days()
        by_date = {d['date']: d for d in days}
        entry = by_date['2026-09-20']
        self.assertTrue(entry['locked'])
        self.assertTrue(entry['rsvp'])
        self.assertIsNone(entry['open_time'])
        self.assertIsNone(entry['close_time'])

    def test_locked_and_offered_rsvps_coexist(self):
        # Coming on two days: Friday is locked by the cutoff, Saturday is
        # still an offered (cancellable) RSVP.
        PickupRSVP.objects.create(user=self.user, date=date(2026, 9, 18))
        PickupRSVP.objects.create(user=self.user, date=date(2026, 9, 19))
        with freeze_now(self.THURSDAY_AFTER_CUTOFF):
            days = self.get_days()
        by_date = {d['date']: d for d in days}
        self.assertTrue(by_date['2026-09-18']['locked'])
        self.assertTrue(by_date['2026-09-18']['rsvp'])
        self.assertFalse(by_date['2026-09-19']['locked'])
        self.assertTrue(by_date['2026-09-19']['rsvp'])


@patch('fulfillment.views._dispatch_sync')
class RSVPFlowTest(PickupBaseTest):

    def rsvp(self, date_str):
        with freeze_now(WEDNESDAY_9AM):
            return self.client.post(
                '/api/pickup/rsvp/', {'date': date_str}, format='json',
            )

    def cancel(self, date_str):
        with freeze_now(WEDNESDAY_9AM):
            return self.client.post(
                '/api/pickup/rsvp/cancel/', {'date': date_str}, format='json',
            )

    def test_rsvp_creates_row_and_log_and_dispatches_sync(self, mock_dispatch):
        response = self.rsvp('2026-09-18')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'date': '2026-09-18', 'rsvp': True})

        rsvp = PickupRSVP.objects.get(user=self.user, date=date(2026, 9, 18))
        self.assertEqual(rsvp.status, 'active')
        log = PickupActionLog.objects.get()
        self.assertEqual(log.action, 'rsvp')
        self.assertEqual(log.rsvp_id, rsvp.id)
        self.assertEqual(log.pickup_date, date(2026, 9, 18))
        self.assertEqual(log.sync_status, 'pending')
        mock_dispatch.assert_called_once_with(log)

    def test_rsvp_rejects_non_offered_day(self, mock_dispatch):
        response = self.rsvp('2026-09-17')  # a Thursday
        self.assertEqual(response.status_code, 400)
        self.assertIn('error', response.json())
        self.assertEqual(PickupRSVP.objects.count(), 0)
        mock_dispatch.assert_not_called()

    def test_rsvp_rejects_closure_date(self, mock_dispatch):
        PickupClosure.objects.create(date=date(2026, 9, 18))
        self.assertEqual(self.rsvp('2026-09-18').status_code, 400)

    def test_rsvp_rejected_past_the_noon_cutoff(self, mock_dispatch):
        # Thursday 12:00 — Friday can no longer be announced.
        with freeze_now(datetime(2026, 9, 17, 12, 0)):
            response = self.client.post(
                '/api/pickup/rsvp/', {'date': '2026-09-18'}, format='json',
            )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(PickupRSVP.objects.exists())
        mock_dispatch.assert_not_called()

    def test_cancel_still_allowed_past_the_cutoff(self, mock_dispatch):
        # A no-show heads-up is welcome at any time; only announcing is
        # deadline-bound.
        PickupRSVP.objects.create(user=self.user, date=date(2026, 9, 18))
        with freeze_now(datetime(2026, 9, 18, 9, 0)):
            response = self.client.post(
                '/api/pickup/rsvp/cancel/', {'date': '2026-09-18'},
                format='json',
            )
        self.assertEqual(response.status_code, 200)
        rsvp = PickupRSVP.objects.get()
        self.assertEqual(rsvp.status, PickupRSVP.STATUS_CANCELLED)
        mock_dispatch.assert_called_once()

    def test_rsvp_rejects_malformed_date(self, mock_dispatch):
        self.assertEqual(self.rsvp('vrijdag').status_code, 400)
        with freeze_now(WEDNESDAY_9AM):
            response = self.client.post('/api/pickup/rsvp/', {}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_re_rsvp_is_idempotent_no_new_log(self, mock_dispatch):
        self.rsvp('2026-09-18')
        response = self.rsvp('2026-09-18')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'date': '2026-09-18', 'rsvp': True})
        self.assertEqual(PickupRSVP.objects.count(), 1)
        self.assertEqual(PickupActionLog.objects.count(), 1)
        self.assertEqual(mock_dispatch.call_count, 1)

    def test_cancel_flips_status_and_logs(self, mock_dispatch):
        self.rsvp('2026-09-18')
        response = self.cancel('2026-09-18')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'date': '2026-09-18', 'rsvp': False})

        rsvp = PickupRSVP.objects.get()
        self.assertEqual(rsvp.status, 'cancelled')
        self.assertIsNotNone(rsvp.cancelled_at)
        self.assertEqual(
            list(PickupActionLog.objects.order_by('id').values_list('action', flat=True)),
            ['rsvp', 'cancel'],
        )
        self.assertEqual(mock_dispatch.call_count, 2)

    def test_cancel_without_active_rsvp_is_400(self, mock_dispatch):
        self.assertEqual(self.cancel('2026-09-18').status_code, 400)
        self.rsvp('2026-09-18')
        self.cancel('2026-09-18')
        self.assertEqual(self.cancel('2026-09-18').status_code, 400)

    def test_re_rsvp_after_cancel_reactivates_same_row(self, mock_dispatch):
        self.rsvp('2026-09-18')
        original = PickupRSVP.objects.get()
        self.cancel('2026-09-18')
        response = self.rsvp('2026-09-18')
        self.assertEqual(response.status_code, 200)

        self.assertEqual(PickupRSVP.objects.count(), 1)
        rsvp = PickupRSVP.objects.get()
        self.assertEqual(rsvp.id, original.id)
        self.assertEqual(rsvp.status, 'active')
        self.assertIsNone(rsvp.cancelled_at)
        # rsvp, cancel, rsvp = three log rows.
        self.assertEqual(PickupActionLog.objects.count(), 3)


CUSTOMER_GID = 'gid://shopify/Customer/123456789'


@patch.object(ShopifyService, '_graphql_request')
class CustomerMetafieldMethodsTest(TestCase):
    """The three ShopifyService customer-metafield methods (GraphQL mocked)."""

    def setUp(self):
        self.service = ShopifyService()

    # ---- get_customer_pickup_state ----

    def test_get_pickup_state_reads_all_four_metafields(self, mock_gql):
        mock_gql.return_value = {
            'customer': {
                'queue': {'value': 'Afhalen'},
                'priority': {'value': '80'},
                'pickupPrior': {'value': '{"queue": "Spoed", "priority": 70}'},
                'pickupDate': {'value': '2026-09-26'},
            }
        }
        result = self.service.get_customer_pickup_state(123456789)
        self.assertEqual(result, {
            'queue': 'Afhalen', 'priority': 80,
            'pickup_prior': {'queue': 'Spoed', 'priority': 70},
            'pickup_date': '2026-09-26',
        })

        query, variables = mock_gql.call_args.args
        self.assertEqual(variables, {'id': CUSTOMER_GID})
        self.assertIn('metafield(namespace: "custom", key: "queue")', query)
        self.assertIn('metafield(namespace: "custom", key: "priority")', query)
        self.assertIn(
            'metafield(namespace: "custom", key: "pickup_prior")', query,
        )
        self.assertIn(
            'metafield(namespace: "custom", key: "pickup_date")', query,
        )

    def test_get_pickup_state_absent_metafields_are_none(self, mock_gql):
        mock_gql.return_value = {
            'customer': {
                'queue': None, 'priority': None,
                'pickupPrior': None, 'pickupDate': None,
            }
        }
        result = self.service.get_customer_pickup_state(123456789)
        self.assertEqual(result, {
            'queue': None, 'priority': None,
            'pickup_prior': None, 'pickup_date': None,
        })

    def test_get_pickup_state_non_int_priority_is_none(self, mock_gql):
        mock_gql.return_value = {
            'customer': {
                'queue': {'value': 'Spoed'},
                'priority': {'value': 'hoog'},
                'pickupPrior': None,
                'pickupDate': None,
            }
        }
        result = self.service.get_customer_pickup_state(123456789)
        self.assertEqual(result, {
            'queue': 'Spoed', 'priority': None,
            'pickup_prior': None, 'pickup_date': None,
        })

    def test_get_pickup_state_corrupt_prior_is_none(self, mock_gql):
        for raw in ['not json', '[1, 2]', '"just a string"']:
            mock_gql.return_value = {
                'customer': {
                    'queue': None, 'priority': None,
                    'pickupPrior': {'value': raw},
                }
            }
            result = self.service.get_customer_pickup_state(123456789)
            self.assertIsNone(result['pickup_prior'], raw)

    def test_get_pickup_state_unknown_customer_is_none(self, mock_gql):
        mock_gql.return_value = {'customer': None}
        self.assertIsNone(self.service.get_customer_pickup_state(123456789))

    def test_get_pickup_state_graphql_error_is_none(self, mock_gql):
        mock_gql.return_value = None
        self.assertIsNone(self.service.get_customer_pickup_state(123456789))

    # ---- set_customer_metafield ----

    def test_set_metafield_success(self, mock_gql):
        mock_gql.return_value = {
            'metafieldsSet': {
                'metafields': [{'id': 'gid://shopify/Metafield/1', 'value': 'Afhalen'}],
                'userErrors': [],
            }
        }
        result = self.service.set_customer_metafield(
            123456789, 'queue', 'Afhalen', 'single_line_text_field',
        )
        self.assertEqual(
            result, {'id': 'gid://shopify/Metafield/1', 'value': 'Afhalen'},
        )

        query, variables = mock_gql.call_args.args
        self.assertIn('metafieldsSet(metafields: $metafields)', query)
        self.assertEqual(variables, {
            'metafields': [{
                'ownerId': CUSTOMER_GID,
                'namespace': 'custom',
                'key': 'queue',
                'type': 'single_line_text_field',
                'value': 'Afhalen',
            }]
        })

    def test_set_metafield_integer_is_sent_as_string(self, mock_gql):
        mock_gql.return_value = {
            'metafieldsSet': {
                'metafields': [{'id': 'gid://shopify/Metafield/2', 'value': '80'}],
                'userErrors': [],
            }
        }
        self.service.set_customer_metafield(
            123456789, 'priority', '80', 'number_integer',
        )
        variables = mock_gql.call_args.args[1]
        self.assertEqual(variables['metafields'][0]['value'], '80')
        self.assertEqual(variables['metafields'][0]['type'], 'number_integer')

    def test_set_metafield_user_errors_is_none(self, mock_gql):
        mock_gql.return_value = {
            'metafieldsSet': {
                'metafields': [],
                'userErrors': [{'field': ['value'], 'message': 'not a valid choice'}],
            }
        }
        self.assertIsNone(self.service.set_customer_metafield(
            123456789, 'queue', 'Nonsense', 'single_line_text_field',
        ))

    def test_set_metafield_graphql_error_is_none(self, mock_gql):
        mock_gql.return_value = None
        self.assertIsNone(self.service.set_customer_metafield(
            123456789, 'queue', 'Afhalen', 'single_line_text_field',
        ))

    # ---- delete_customer_metafield ----

    def test_delete_metafield_success(self, mock_gql):
        mock_gql.return_value = {
            'metafieldsDelete': {
                'deletedMetafields': [{'ownerId': CUSTOMER_GID, 'key': 'queue'}],
                'userErrors': [],
            }
        }
        self.assertTrue(
            self.service.delete_customer_metafield(123456789, 'queue')
        )

        query, variables = mock_gql.call_args.args
        self.assertIn('metafieldsDelete(metafields: $metafields)', query)
        self.assertIn('$metafields: [MetafieldIdentifierInput!]!', query)
        self.assertEqual(variables, {
            'metafields': [{
                'ownerId': CUSTOMER_GID,
                'namespace': 'custom',
                'key': 'queue',
            }]
        })

    def test_delete_nonexistent_metafield_is_success(self, mock_gql):
        # Shopify reports no userErrors for an already-absent metafield.
        mock_gql.return_value = {
            'metafieldsDelete': {'deletedMetafields': [], 'userErrors': []}
        }
        self.assertTrue(
            self.service.delete_customer_metafield(123456789, 'priority')
        )

    def test_delete_metafield_user_errors_is_false(self, mock_gql):
        mock_gql.return_value = {
            'metafieldsDelete': {
                'deletedMetafields': [],
                'userErrors': [{'field': None, 'message': 'boom'}],
            }
        }
        self.assertFalse(
            self.service.delete_customer_metafield(123456789, 'queue')
        )

    def test_delete_metafield_graphql_error_is_false(self, mock_gql):
        mock_gql.return_value = None
        self.assertFalse(
            self.service.delete_customer_metafield(123456789, 'queue')
        )


class ShopifySyncPushTest(PickupBaseTest):
    """push_pickup_action semantics: read-modify-write, idempotent, never
    lowering a priority, never touching staff-set values."""

    @property
    def pickup_day(self):
        """A dynamic upcoming pickup day: sync logic compares RSVP rows
        against the REAL local date, so fixed dates would rot."""
        return timezone.localdate() + timedelta(days=2)

    def make_log(self, action='rsvp'):
        # Mirror production: the view flips the RSVP row to 'cancelled'
        # BEFORE dispatching a cancel sync, so the guard against other
        # active RSVPs never counts the row being cancelled itself.
        rsvp = PickupRSVP.objects.create(
            user=self.user, date=self.pickup_day,
            status='cancelled' if action == 'cancel' else 'active',
        )
        return PickupActionLog.objects.create(
            user=self.user, rsvp=rsvp, action=action,
            pickup_date=self.pickup_day,
        )

    def mock_service(self, queue=None, priority=None, prior=None,
                     pickup_date=None, current=Ellipsis):
        """A ShopifyService mock with a canned read and successful writes."""
        service = MagicMock()
        if current is Ellipsis:
            current = {
                'queue': queue, 'priority': priority, 'pickup_prior': prior,
                'pickup_date': pickup_date,
            }
        service.get_customer_pickup_state.return_value = current
        service.set_customer_metafield.return_value = {'id': 'x', 'value': 'y'}
        service.delete_customer_metafield.return_value = True
        return service

    def set_calls(self, service):
        """(key, value) per set_customer_metafield call, in order."""
        return [
            (c.args[1], c.args[2])
            for c in service.set_customer_metafield.call_args_list
        ]

    def delete_calls(self, service):
        return [
            c.args[1] for c in service.delete_customer_metafield.call_args_list
        ]

    def push(self, log, service):
        with patch(
            'fulfillment.services.shopify_sync.ShopifyService',
            return_value=service,
        ) as mock_cls:
            result = shopify_sync.push_pickup_action(log)
        return result, mock_cls

    def test_skipped_without_customer_id(self):
        for raw in [None, '', 'not-a-number']:
            self.user.shopify_customer_id = raw
            self.user.save()
            log = self.make_log()
            (status, text), mock_cls = self.push(log, self.mock_service())
            self.assertEqual(status, 'skipped')
            self.assertIn('No linked Shopify customer', text)
            mock_cls.assert_not_called()  # zero Shopify calls
            PickupRSVP.objects.all().delete()

    def test_rsvp_captures_prior_then_writes_queue_and_priority(self):
        log = self.make_log()
        service = self.mock_service(queue=None, priority=None)
        (status, text), _ = self.push(log, service)

        self.assertEqual(status, 'success')
        service.get_customer_pickup_state.assert_called_once_with(123456789)
        calls = self.set_calls(service)
        # Capture-before-write: the snapshot MUST be the first write, so a
        # retry can never record our own values as "prior".
        self.assertEqual(len(calls), 4)
        self.assertEqual(calls[0][0], 'pickup_prior')
        self.assertEqual(
            {'queue': None, 'priority': None},
            {k: v for k, v in json.loads(calls[0][1]).items()
             if k != 'captured_at'},
        )
        self.assertEqual(calls[1], ('queue', 'Afhalen'))
        self.assertEqual(calls[2], ('priority', '80'))
        self.assertEqual(calls[3], ('pickup_date', self.pickup_day.isoformat()))
        service.delete_customer_metafield.assert_not_called()
        self.assertIn("queue None -> 'Afhalen'", text)
        self.assertIn('priority None -> 80', text)

    def test_rsvp_snapshot_records_staff_values(self):
        # The 70-scenario, capture half: staff priority 70 + queue 'Spoed'
        # land in the snapshot before we overwrite them.
        log = self.make_log()
        service = self.mock_service(queue='Spoed', priority=70)
        (status, _), _ = self.push(log, service)

        self.assertEqual(status, 'success')
        calls = self.set_calls(service)
        self.assertEqual(calls[0][0], 'pickup_prior')
        snapshot = json.loads(calls[0][1])
        self.assertEqual(snapshot['queue'], 'Spoed')
        self.assertEqual(snapshot['priority'], 70)
        self.assertEqual(calls[1], ('queue', 'Afhalen'))
        self.assertEqual(calls[2], ('priority', '80'))
        self.assertEqual(calls[3], ('pickup_date', self.pickup_day.isoformat()))

    def test_rsvp_existing_prior_is_never_overwritten(self):
        # Second date / retry / unfinished earlier cycle: the snapshot in
        # place is the true pre-pickup state and must be kept.
        log = self.make_log()
        service = self.mock_service(
            queue='Afhalen', priority=80,
            prior={'queue': 'Spoed', 'priority': 70},
            pickup_date=self.pickup_day.isoformat(),
        )
        (status, text), _ = self.push(log, service)

        self.assertEqual(status, 'success')
        service.set_customer_metafield.assert_not_called()
        self.assertIn('already in sync', text)

    def test_rsvp_never_lowers_existing_priority(self):
        log = self.make_log()
        service = self.mock_service(queue='Spoed', priority=90)
        (status, _), _ = self.push(log, service)

        self.assertEqual(status, 'success')
        # Snapshot + queue + date are written, but priority 90 stays.
        self.assertEqual(
            [k for k, _ in self.set_calls(service)],
            ['pickup_prior', 'queue', 'pickup_date'],
        )

    def test_rsvp_raises_low_priority_to_80(self):
        log = self.make_log()
        service = self.mock_service(
            queue='Afhalen', priority=30,
            prior={'queue': None, 'priority': 30},
            pickup_date=self.pickup_day.isoformat(),
        )
        (status, _), _ = self.push(log, service)

        self.assertEqual(status, 'success')
        service.set_customer_metafield.assert_called_once_with(
            123456789, 'priority', '80', 'number_integer',
        )

    def test_cancel_restores_prior_values(self):
        # The 70-scenario, restore half: accidental select+deselect gives
        # staff their 70 (and queue 'Spoed') back, snapshot dropped.
        log = self.make_log(action='cancel')
        service = self.mock_service(
            queue='Afhalen', priority=80,
            prior={'queue': 'Spoed', 'priority': 70},
            pickup_date=self.pickup_day.isoformat(),
        )
        (status, text), _ = self.push(log, service)

        self.assertEqual(status, 'success')
        self.assertEqual(
            self.set_calls(service), [('queue', 'Spoed'), ('priority', '70')],
        )
        self.assertEqual(
            self.delete_calls(service), ['pickup_date', 'pickup_prior'],
        )
        self.assertIn("queue restored to 'Spoed'", text)
        self.assertIn('priority restored to 70', text)

    def test_cancel_with_empty_prior_deletes_own_values(self):
        # Snapshot says there was nothing before: restore = delete ours.
        log = self.make_log(action='cancel')
        service = self.mock_service(
            queue='Afhalen', priority=80,
            prior={'queue': None, 'priority': None},
            pickup_date=self.pickup_day.isoformat(),
        )
        (status, _), _ = self.push(log, service)

        self.assertEqual(status, 'success')
        service.set_customer_metafield.assert_not_called()
        self.assertEqual(
            self.delete_calls(service),
            ['queue', 'priority', 'pickup_date', 'pickup_prior'],
        )

    def test_cancel_without_snapshot_falls_back_to_delete(self):
        # Cycle started before the snapshot feature existed.
        log = self.make_log(action='cancel')
        service = self.mock_service(
            queue='Afhalen', priority=80,
            pickup_date=self.pickup_day.isoformat(),
        )
        (status, _), _ = self.push(log, service)

        self.assertEqual(status, 'success')
        self.assertEqual(
            self.delete_calls(service), ['queue', 'priority', 'pickup_date'],
        )
        service.set_customer_metafield.assert_not_called()

    def test_cancel_leaves_staff_values_untouched(self):
        log = self.make_log(action='cancel')
        # Staff moved the customer to 'Spoed' with priority 65 mid-RSVP:
        # neither value is ours any more, only the snapshot is dropped.
        service = self.mock_service(
            queue='Spoed', priority=65,
            prior={'queue': None, 'priority': 70},
        )
        (status, text), _ = self.push(log, service)

        self.assertEqual(status, 'success')
        service.set_customer_metafield.assert_not_called()
        self.assertEqual(self.delete_calls(service), ['pickup_prior'])
        self.assertIn('prior snapshot dropped', text)

    def test_cancel_restores_queue_but_keeps_staff_priority(self):
        # Staff raised priority to 95 mid-RSVP: the 95 wins over the
        # snapshot's 70, but the queue (still ours) is restored.
        log = self.make_log(action='cancel')
        service = self.mock_service(
            queue='Afhalen', priority=95,
            prior={'queue': None, 'priority': 70},
        )
        (status, _), _ = self.push(log, service)

        self.assertEqual(status, 'success')
        service.set_customer_metafield.assert_not_called()
        self.assertEqual(self.delete_calls(service), ['queue', 'pickup_prior'])

    def test_cancel_with_other_active_rsvp_only_moves_pickup_date(self):
        # Coming on two days; de-selecting the later one must keep
        # queue/priority/snapshot but move pickup_date to the remaining day.
        log = self.make_log(action='cancel')
        upcoming = timezone.localdate() + timedelta(days=1)
        PickupRSVP.objects.create(user=self.user, date=upcoming)
        service = self.mock_service(
            queue='Afhalen', priority=80,
            prior={'queue': None, 'priority': 70},
            pickup_date=self.pickup_day.isoformat(),
        )
        (status, text), _ = self.push(log, service)

        self.assertEqual(status, 'success')
        self.assertIn('other active RSVPs remain', text)
        self.assertEqual(
            self.set_calls(service), [('pickup_date', upcoming.isoformat())],
        )
        service.delete_customer_metafield.assert_not_called()

    def test_cancel_with_other_active_rsvp_same_date_is_noop(self):
        # pickup_date already points at the remaining day: zero writes.
        log = self.make_log(action='cancel')
        upcoming = timezone.localdate() + timedelta(days=1)
        PickupRSVP.objects.create(user=self.user, date=upcoming)
        service = self.mock_service(
            queue='Afhalen', priority=80,
            pickup_date=upcoming.isoformat(),
        )
        (status, text), _ = self.push(log, service)

        self.assertEqual(status, 'success')
        service.set_customer_metafield.assert_not_called()
        service.delete_customer_metafield.assert_not_called()

    def test_cancel_with_only_past_active_rsvp_still_reverts(self):
        # A spent RSVP (date passed, never cancelled) must not block the
        # revert: its queue entry is staff's to clear during pickup.
        log = self.make_log(action='cancel')
        past = timezone.localdate() - timedelta(days=7)
        PickupRSVP.objects.create(user=self.user, date=past)
        service = self.mock_service(
            queue='Afhalen', priority=80,
            pickup_date=self.pickup_day.isoformat(),
        )
        (status, _), _ = self.push(log, service)

        self.assertEqual(status, 'success')
        self.assertEqual(
            self.delete_calls(service), ['queue', 'priority', 'pickup_date'],
        )

    def test_rsvp_earliest_of_multiple_dates_wins(self):
        # RSVP for a later day while an earlier one is active: pickup_date
        # must say the EARLIEST upcoming day.
        earlier = timezone.localdate() + timedelta(days=1)
        PickupRSVP.objects.create(user=self.user, date=earlier)
        log = self.make_log()  # active RSVP at +2 days
        service = self.mock_service(
            queue='Afhalen', priority=80,
            prior={'queue': None, 'priority': None},
            pickup_date=self.pickup_day.isoformat(),
        )
        (status, _), _ = self.push(log, service)

        self.assertEqual(status, 'success')
        self.assertEqual(
            self.set_calls(service), [('pickup_date', earlier.isoformat())],
        )

    def test_customer_not_found_is_failed_for_retry(self):
        log = self.make_log()
        service = self.mock_service(current=None)
        (status, text), _ = self.push(log, service)

        self.assertEqual(status, 'failed')
        self.assertIn('Could not read pickup state', text)
        service.set_customer_metafield.assert_not_called()

    def test_write_error_is_failed(self):
        log = self.make_log()
        service = self.mock_service(queue=None, priority=None)
        service.set_customer_metafield.return_value = None
        (status, text), _ = self.push(log, service)

        self.assertEqual(status, 'failed')
        self.assertIn('failed', text)

    def test_delete_error_is_failed(self):
        log = self.make_log(action='cancel')
        service = self.mock_service(queue='Afhalen', priority=80)
        service.delete_customer_metafield.return_value = False
        (status, text), _ = self.push(log, service)

        self.assertEqual(status, 'failed')

    def test_unexpected_exception_is_failed_not_raise(self):
        log = self.make_log()
        service = self.mock_service()
        service.get_customer_pickup_state.side_effect = RuntimeError('boom')
        (status, text), _ = self.push(log, service)

        self.assertEqual(status, 'failed')
        self.assertIn('boom', text)


class SyncTaskTest(PickupBaseTest):

    def make_log(self):
        rsvp = PickupRSVP.objects.create(user=self.user, date=date(2026, 9, 18))
        return PickupActionLog.objects.create(
            user=self.user, rsvp=rsvp, action='rsvp',
            pickup_date=date(2026, 9, 18),
        )

    def test_success_updates_log_row(self):
        log = self.make_log()
        with patch(
            'fulfillment.services.shopify_sync.push_pickup_action',
            return_value=('success', 'Customer 123456789: queue set'),
        ):
            sync_pickup_action(log.id)
        log.refresh_from_db()
        self.assertEqual(log.sync_status, 'success')
        self.assertEqual(log.sync_attempts, 1)
        self.assertEqual(log.sync_response, 'Customer 123456789: queue set')

    def test_skipped_does_not_count_an_attempt(self):
        # An unlinked user is the real skip case: no Shopify customer to
        # write to, and no Shopify calls at all.
        self.user.shopify_customer_id = None
        self.user.save()
        log = self.make_log()
        sync_pickup_action(log.id)
        log.refresh_from_db()
        self.assertEqual(log.sync_status, 'skipped')
        self.assertEqual(log.sync_attempts, 0)
        self.assertIn('No linked Shopify customer', log.sync_response)

    def test_failure_updates_log_row_and_raises_for_retry(self):
        log = self.make_log()
        with patch(
            'fulfillment.services.shopify_sync.push_pickup_action',
            return_value=('failed', 'Shopify error: boom'),
        ):
            # Called directly (no worker), so retry() re-raises the exc.
            with self.assertRaises(Exception):
                sync_pickup_action(log.id)
        log.refresh_from_db()
        self.assertEqual(log.sync_status, 'failed')
        self.assertEqual(log.sync_attempts, 1)
        self.assertEqual(log.sync_response, 'Shopify error: boom')

    def test_missing_log_row_is_a_noop(self):
        sync_pickup_action(999999)  # must not raise


class PickupReminderTest(PickupBaseTest):
    """The day-before reminder task. Uses the real send_notification: without
    VAPID keys or push subscriptions the channels are skipped, but the
    NotificationDelivery outbox row (the dedupe guard) is still written."""

    # Thursday evening at the send hour; tomorrow is Friday 18 Sep.
    THURSDAY_18 = datetime(2026, 9, 17, 18, 5)

    def freeze_task_now(self, dt):
        return patch('fulfillment.tasks._local_now', return_value=dt)

    def make_rsvp(self, day, user=None, **kwargs):
        return PickupRSVP.objects.create(
            user=user or self.user, date=day, **kwargs,
        )

    def deliveries(self):
        from notifications.models import NotificationDelivery
        return NotificationDelivery.objects.filter(
            dedupe_key__startswith='pickup:',
        )

    def test_reminder_sent_day_before_from_send_hour(self):
        from fulfillment.tasks import send_pickup_reminders
        self.make_rsvp(date(2026, 9, 18))
        with self.freeze_task_now(self.THURSDAY_18):
            result = send_pickup_reminders()
        self.assertEqual(result['sent'], 1)
        delivery = self.deliveries().get()
        self.assertEqual(delivery.user, self.user)
        self.assertEqual(delivery.kind, 'transactional')
        self.assertEqual(
            delivery.dedupe_key,
            f'pickup:{self.user.id}:2026-09-18:reminder',
        )
        self.assertEqual(delivery.data['url'], '/pickup')
        self.assertIn('vrijdag 18 september', delivery.body)
        self.assertIn('10:00', delivery.body)
        self.assertIn('20:00', delivery.body)
        self.assertIsNotNone(delivery.sent_at)

    def test_reminder_sent_for_an_extra_opening_day(self):
        """
        The silent failure this model could have caused: the task used to
        look tomorrow up by WEEKDAY in PickupSchedule, so a Thursday opening
        resolved to None and the whole run returned 'store closed tomorrow'
        — no reminder for anyone who had announced a pickup on 24 december.
        """
        from fulfillment.tasks import send_pickup_reminders
        thursday = date(2026, 9, 17)
        PickupOpening.objects.create(
            date=thursday, open_time=time(10, 0), close_time=time(16, 0),
            reason='Kerstavond',
        )
        self.make_rsvp(thursday)
        # Wednesday evening; tomorrow is that Thursday.
        with self.freeze_task_now(datetime(2026, 9, 16, 18, 5)):
            result = send_pickup_reminders()
        self.assertEqual(result['sent'], 1)
        delivery = self.deliveries().get()
        self.assertIn('donderdag 17 september', delivery.body)
        self.assertIn('10:00', delivery.body)
        self.assertIn('16:00', delivery.body)

    def test_no_reminder_when_a_closure_overrides_the_opening(self):
        from fulfillment.tasks import send_pickup_reminders
        thursday = date(2026, 9, 17)
        PickupOpening.objects.create(
            date=thursday, open_time=time(10, 0), close_time=time(16, 0),
        )
        PickupClosure.objects.create(date=thursday, reason='Toch dicht')
        self.make_rsvp(thursday)
        with self.freeze_task_now(datetime(2026, 9, 16, 18, 5)):
            result = send_pickup_reminders()
        self.assertEqual(result['skipped'], 'store closed tomorrow')
        self.assertEqual(result['stranded_rsvps'], 1)
        self.assertEqual(self.deliveries().count(), 0)

    def test_nothing_sent_before_send_hour(self):
        from fulfillment.tasks import send_pickup_reminders
        self.make_rsvp(date(2026, 9, 18))
        with self.freeze_task_now(datetime(2026, 9, 17, 17, 55)):
            result = send_pickup_reminders()
        self.assertEqual(result, {'skipped': 'before send hour'})
        self.assertEqual(self.deliveries().count(), 0)

    def test_later_runs_do_not_repeat(self):
        from fulfillment.tasks import send_pickup_reminders
        self.make_rsvp(date(2026, 9, 18))
        with self.freeze_task_now(self.THURSDAY_18):
            send_pickup_reminders()
        with self.freeze_task_now(datetime(2026, 9, 17, 21, 10)):
            result = send_pickup_reminders()
        self.assertEqual(result['sent'], 0)
        self.assertEqual(self.deliveries().count(), 1)

    def test_cancelled_rsvp_not_reminded(self):
        from fulfillment.tasks import send_pickup_reminders
        self.make_rsvp(
            date(2026, 9, 18), status=PickupRSVP.STATUS_CANCELLED,
        )
        with self.freeze_task_now(self.THURSDAY_18):
            result = send_pickup_reminders()
        self.assertEqual(result['sent'], 0)
        self.assertEqual(self.deliveries().count(), 0)

    def test_rsvp_for_a_later_date_not_reminded_yet(self):
        from fulfillment.tasks import send_pickup_reminders
        self.make_rsvp(date(2026, 9, 19))  # Saturday, not tomorrow
        with self.freeze_task_now(self.THURSDAY_18):
            result = send_pickup_reminders()
        self.assertEqual(result['sent'], 0)
        self.assertEqual(self.deliveries().count(), 0)

    def test_closure_tomorrow_sends_nothing_and_reports_stranded(self):
        from fulfillment.tasks import send_pickup_reminders
        self.make_rsvp(date(2026, 9, 18))
        PickupClosure.objects.create(date=date(2026, 9, 18), reason='Feestdag')
        with self.freeze_task_now(self.THURSDAY_18):
            result = send_pickup_reminders()
        self.assertEqual(result['skipped'], 'store closed tomorrow')
        self.assertEqual(result['stranded_rsvps'], 1)
        self.assertEqual(self.deliveries().count(), 0)

    def test_no_schedule_tomorrow_sends_nothing(self):
        from fulfillment.tasks import send_pickup_reminders
        # Saturday evening: tomorrow is Sunday, which has no schedule. The
        # RSVP row is created directly - the API would never offer Sunday.
        self.make_rsvp(date(2026, 9, 20))
        with self.freeze_task_now(datetime(2026, 9, 19, 18, 5)):
            result = send_pickup_reminders()
        self.assertEqual(result['skipped'], 'store closed tomorrow')
        self.assertEqual(self.deliveries().count(), 0)

    def test_each_rsvper_gets_their_own_reminder(self):
        from fulfillment.tasks import send_pickup_reminders
        other = User.objects.create_user(
            username='joke', email='joke@example.com', password='x',
        )
        self.make_rsvp(date(2026, 9, 18))
        self.make_rsvp(date(2026, 9, 18), user=other)
        with self.freeze_task_now(self.THURSDAY_18):
            result = send_pickup_reminders()
        self.assertEqual(result['sent'], 2)
        self.assertEqual(
            set(self.deliveries().values_list('user__email', flat=True)),
            {'piet@example.com', 'joke@example.com'},
        )
