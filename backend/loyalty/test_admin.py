"""
PointsBalanceAdmin.trigger_full_sync must never leave a dispatch failure
silent. 02-12-2026: `.delay()` raising `ModuleNotFoundError` (a missing
`packaging`) was swallowed with no error shown and nothing logged.

The action now falls back to running the sync inline when Celery cannot be
reached - the same "queue, else run now" degrade the Campagne Studio and
the pickup-sync views already use elsewhere in this codebase - and reports
honestly when even that fails.
"""
from unittest.mock import MagicMock, patch

from django.contrib.admin.sites import AdminSite
from django.contrib.auth import get_user_model
from django.contrib.messages.storage.fallback import FallbackStorage
from django.test import RequestFactory, TestCase

from loyalty.admin import PointsBalanceAdmin
from loyalty.models import PointsBalance

User = get_user_model()


def _request_with_messages():
    request = RequestFactory().post('/admin/loyalty/pointsbalance/')
    request.session = {}
    request._messages = FallbackStorage(request)
    return request


def _message_strings(request):
    return [str(m.message) for m in request._messages]


class TriggerFullSyncActionTests(TestCase):

    def setUp(self):
        self.user = User.objects.create_user(
            username='sync1', email='sync1@example.com', password='pw12345!',
            shopify_customer_id='cust-1',
        )
        self.balance = PointsBalance.objects.create(user=self.user, balance=10)
        self.no_shopify_user = User.objects.create_user(
            username='sync2', email='sync2@example.com', password='pw12345!',
        )
        self.no_shopify_balance = PointsBalance.objects.create(
            user=self.no_shopify_user, balance=0)
        self.admin = PointsBalanceAdmin(PointsBalance, AdminSite())

    @patch('loyalty.tasks.full_sync_user_points')
    def test_dispatches_to_celery_when_available(self, mock_task):
        request = _request_with_messages()
        self.admin.trigger_full_sync(
            request, PointsBalance.objects.filter(pk=self.balance.pk))

        mock_task.delay.assert_called_once_with(self.user.id)
        mock_task.assert_not_called()  # the task itself must not run inline
        messages = _message_strings(request)
        self.assertTrue(any('dispatched for 1' in m for m in messages), messages)

    @patch('loyalty.tasks.full_sync_user_points')
    def test_skips_users_without_a_shopify_link(self, mock_task):
        request = _request_with_messages()
        self.admin.trigger_full_sync(
            request, PointsBalance.objects.filter(pk=self.no_shopify_balance.pk))

        mock_task.delay.assert_not_called()
        messages = _message_strings(request)
        self.assertTrue(
            any('No users with Shopify accounts' in m for m in messages), messages)

    @patch('loyalty.tasks.full_sync_user_points')
    def test_falls_back_to_synchronous_run_when_dispatch_fails(self, mock_task):
        """The 02-12-2026 shape: .delay() raises ModuleNotFoundError. Must
        not 500, must say so, and must actually still run the sync."""
        mock_task.delay.side_effect = ModuleNotFoundError(
            "No module named 'packaging'")
        request = _request_with_messages()

        self.admin.trigger_full_sync(
            request, PointsBalance.objects.filter(pk=self.balance.pk))

        mock_task.delay.assert_called_once_with(self.user.id)
        mock_task.assert_called_once_with(self.user.id)  # fell back to inline
        messages = _message_strings(request)
        self.assertTrue(
            any('Task queue unavailable' in m for m in messages), messages)
        self.assertFalse(any('dispatched for' in m for m in messages), messages)

    @patch('loyalty.tasks.full_sync_user_points')
    def test_reports_an_error_when_both_queue_and_inline_run_fail(self, mock_task):
        mock_task.delay.side_effect = ModuleNotFoundError("No module named 'packaging'")
        mock_task.side_effect = RuntimeError('Shopify unreachable')
        request = _request_with_messages()

        # Must not raise out of the admin action (no 500 to staff).
        self.admin.trigger_full_sync(
            request, PointsBalance.objects.filter(pk=self.balance.pk))

        messages = _message_strings(request)
        self.assertTrue(
            any('could not be queued or run' in m for m in messages), messages)

    @patch('loyalty.tasks.full_sync_user_points')
    def test_logs_the_dispatch_failure(self, mock_task):
        mock_task.delay.side_effect = ModuleNotFoundError("No module named 'packaging'")
        request = _request_with_messages()

        with self.assertLogs('loyalty.admin', level='ERROR') as log:
            self.admin.trigger_full_sync(
                request, PointsBalance.objects.filter(pk=self.balance.pk))

        self.assertTrue(
            any('full_sync_user_points' in record.getMessage()
                for record in log.records))
