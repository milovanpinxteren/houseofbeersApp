"""
BroadcastAdmin's two `.delay()` dispatch sites must degrade, never 500, and
must never leave a Broadcast looking sent/queued when nothing was queued.

02-12-2026: a missing transitive dependency (`packaging`) made every
`.delay()` in the web process raise `ModuleNotFoundError`. Before this fix,
both call sites here were bare `.delay()` calls with no exception handling
- a staff member clicking "Send now" or the "Send selected messages now"
action would have hit a 500, with no record of what (if anything) happened.

Deliberately NOT testing an inline-fallback for broadcasts: unlike the
points-recalculation action, sending a broadcast inline would block the
admin request while messaging customers, so the correct behaviour here is
"fail visibly, send nothing" (see also loyalty/test_admin.py, which does
exercise the synchronous fallback for the points action).
"""
from unittest.mock import MagicMock, patch

from django.contrib.admin.sites import AdminSite
from django.contrib.auth import get_user_model
from django.contrib.messages.storage.fallback import FallbackStorage
from django.test import RequestFactory, TestCase

from notifications.admin import BroadcastAdmin
from notifications.models import Broadcast

User = get_user_model()


def _request_with_messages(user=None):
    request = RequestFactory().post('/admin/notifications/broadcast/add/')
    request.session = {}
    request._messages = FallbackStorage(request)
    request.user = user
    return request


def _message_strings(request):
    return [str(m.message) for m in request._messages]


class SaveModelDispatchTests(TestCase):
    """The "Send now" path: save_model -> save_related dispatches on save."""

    def setUp(self):
        self.staff = User.objects.create_user(
            username='staff', email='staff@example.com', password='pw12345!',
            is_staff=True,
        )
        self.admin = BroadcastAdmin(Broadcast, AdminSite())

    def _save_now(self, request):
        obj = Broadcast(
            title='New drop', body='Fresh beers just landed.',
            audience=Broadcast.AUDIENCE_ALL, send_now=True,
        )
        self.admin.save_model(request, obj, MagicMock(), change=False)
        self.admin.save_related(request, MagicMock(), [], change=False)
        return obj

    @patch('notifications.tasks.send_broadcast')
    def test_successful_dispatch_reports_queued(self, mock_task):
        request = _request_with_messages(self.staff)
        obj = self._save_now(request)

        mock_task.delay.assert_called_once_with(obj.pk)
        obj.refresh_from_db()
        # The task itself (mocked here) is what moves status to SENDING/SENT;
        # a successful dispatch just hands it off.
        self.assertEqual(obj.status, Broadcast.STATUS_DRAFT)
        self.assertTrue(any('queued for' in m for m in _message_strings(request)))

    @patch('notifications.tasks.send_broadcast')
    def test_dispatch_failure_does_not_raise_and_marks_failed(self, mock_task):
        mock_task.delay.side_effect = ModuleNotFoundError(
            "No module named 'packaging'")
        request = _request_with_messages(self.staff)

        obj = self._save_now(request)  # must not raise -> no 500 to staff

        obj.refresh_from_db()
        self.assertEqual(obj.status, Broadcast.STATUS_FAILED)
        self.assertIn('packaging', obj.error)

    @patch('notifications.tasks.send_broadcast')
    def test_dispatch_failure_message_is_an_error_not_a_success_claim(self, mock_task):
        mock_task.delay.side_effect = ModuleNotFoundError(
            "No module named 'packaging'")
        request = _request_with_messages(self.staff)

        self._save_now(request)

        messages = _message_strings(request)
        self.assertTrue(any('could not be queued' in m for m in messages), messages)
        self.assertFalse(any('queued for' in m for m in messages), messages)

    @patch('notifications.tasks.send_broadcast')
    def test_dispatch_failure_is_logged_with_traceback(self, mock_task):
        mock_task.delay.side_effect = ModuleNotFoundError(
            "No module named 'packaging'")
        request = _request_with_messages(self.staff)

        with self.assertLogs('notifications.admin', level='ERROR') as log:
            self._save_now(request)

        self.assertTrue(
            any('send_broadcast' in r.getMessage() for r in log.records))


class QueueSelectedActionTests(TestCase):
    """The "Send selected messages now" bulk action."""

    def setUp(self):
        self.admin = BroadcastAdmin(Broadcast, AdminSite())

    def _broadcast(self, **kwargs):
        kwargs.setdefault('title', 'New drop')
        kwargs.setdefault('body', 'Fresh beers just landed.')
        kwargs.setdefault('status', Broadcast.STATUS_DRAFT)
        return Broadcast.objects.create(**kwargs)

    @patch('notifications.tasks.send_broadcast')
    def test_queues_eligible_broadcasts(self, mock_task):
        b = self._broadcast()
        request = _request_with_messages()

        self.admin.queue_selected(request, Broadcast.objects.filter(pk=b.pk))

        mock_task.delay.assert_called_once_with(b.pk)
        b.refresh_from_db()
        self.assertEqual(b.status, Broadcast.STATUS_DRAFT)
        self.assertTrue(any('Queued 1' in m for m in _message_strings(request)))

    @patch('notifications.tasks.send_broadcast')
    def test_dispatch_failure_marks_failed_not_queued(self, mock_task):
        mock_task.delay.side_effect = ModuleNotFoundError(
            "No module named 'packaging'")
        b = self._broadcast()
        request = _request_with_messages()

        self.admin.queue_selected(request, Broadcast.objects.filter(pk=b.pk))

        b.refresh_from_db()
        self.assertEqual(b.status, Broadcast.STATUS_FAILED)
        self.assertIn('packaging', b.error)
        messages = _message_strings(request)
        self.assertFalse(any('Queued 1' in m for m in messages), messages)
        self.assertTrue(any('Could not queue 1' in m for m in messages), messages)

    @patch('notifications.tasks.send_broadcast')
    def test_dispatch_failure_does_not_abandon_the_rest_of_the_selection(self, mock_task):
        """One broadcast failing to queue must not stop the others."""
        good = self._broadcast(title='Good one')
        bad = self._broadcast(title='Bad one')

        def delay(pk):
            if pk == bad.pk:
                raise ModuleNotFoundError("No module named 'packaging'")

        mock_task.delay.side_effect = delay
        request = _request_with_messages()

        self.admin.queue_selected(
            request, Broadcast.objects.filter(pk__in=[good.pk, bad.pk]))

        good.refresh_from_db()
        bad.refresh_from_db()
        self.assertEqual(good.status, Broadcast.STATUS_DRAFT)
        self.assertEqual(bad.status, Broadcast.STATUS_FAILED)
        messages = _message_strings(request)
        self.assertTrue(any('Queued 1' in m for m in messages), messages)
        self.assertTrue(any('Could not queue 1' in m for m in messages), messages)

    @patch('notifications.tasks.send_broadcast')
    def test_already_sent_broadcast_is_skipped_not_requeued(self, mock_task):
        b = self._broadcast(status=Broadcast.STATUS_SENT)
        request = _request_with_messages()

        self.admin.queue_selected(request, Broadcast.objects.filter(pk=b.pk))

        mock_task.delay.assert_not_called()
        self.assertTrue(any('Skipped 1' in m for m in _message_strings(request)))
