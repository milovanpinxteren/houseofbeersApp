"""
Tests for the service notifications API (/api/service/notifications/) — the
surface hob uses to schedule and cancel drop-reminder pushes: HMAC auth, the
idempotent broadcast upsert and the cancel no-op semantics.

Nothing here may actually send: the whole point of the endpoint is that it
writes a scheduled row and lets the existing 5-minute poller do the fan-out.
"""
import hashlib
import hmac
import json

from django.test import TestCase, override_settings
from django.utils import timezone

from .models import Broadcast

SECRET = 'test-secret'

UPSERT_URL = '/api/service/notifications/upsert/'
CANCEL_URL = '/api/service/notifications/cancel/'


def sign(body: bytes, secret: str = SECRET) -> str:
    return 'sha256=' + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def upsert_payload(**overrides):
    payload = {
        'external_ref': 'hob:drop:2026-12-12:reminder',
        'title': 'Over een uur: de drop',
        'body': 'De bieren van vrijdag gaan over een uur online.',
        'url': '/shop',
        'kind': 'announcement',
        'audience': 'push_only',
        'scheduled_for': (
            timezone.now() + timezone.timedelta(hours=1)
        ).isoformat(),
    }
    payload.update(overrides)
    return payload


@override_settings(SERVICE_API_HMAC_SECRET=SECRET)
class ServiceNotificationsApiTests(TestCase):
    def _post(self, url, payload, secret=SECRET, signature=None):
        body = json.dumps(payload).encode()
        headers = {}
        if signature is not None:
            headers['HTTP_X_SIGNATURE'] = signature
        elif secret is not None:
            headers['HTTP_X_SIGNATURE'] = sign(body, secret)
        return self.client.post(
            url, body, content_type='application/json', **headers,
        )

    # --- auth ----------------------------------------------------------

    def test_bad_signature_rejected(self):
        response = self._post(UPSERT_URL, upsert_payload(), secret='wrong')
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Broadcast.objects.exists())

    def test_missing_signature_rejected(self):
        response = self._post(UPSERT_URL, upsert_payload(), secret=None)
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Broadcast.objects.exists())

    @override_settings(SERVICE_API_HMAC_SECRET='')
    def test_unconfigured_api_disabled(self):
        response = self._post(UPSERT_URL, upsert_payload())
        self.assertEqual(response.status_code, 503)

    # --- upsert: create ------------------------------------------------

    def test_create(self):
        response = self._post(UPSERT_URL, upsert_payload())
        self.assertEqual(response.status_code, 201)
        data = response.json()
        self.assertEqual(data['status'], 'created')
        self.assertEqual(data['broadcast_status'], Broadcast.STATUS_SCHEDULED)

        broadcast = Broadcast.objects.get(pk=data['id'])
        self.assertEqual(broadcast.external_ref,
                         'hob:drop:2026-12-12:reminder')
        self.assertEqual(broadcast.title, 'Over een uur: de drop')
        self.assertEqual(broadcast.url, '/shop')
        self.assertEqual(broadcast.kind, 'announcement')
        self.assertEqual(broadcast.audience, Broadcast.AUDIENCE_PUSH_ONLY)
        # The beat task only looks at status + scheduled_for.
        self.assertEqual(broadcast.status, Broadcast.STATUS_SCHEDULED)
        self.assertIsNotNone(broadcast.scheduled_for)

    def test_minimal_payload_defaults(self):
        response = self._post(UPSERT_URL, {
            'external_ref': 'hob:drop:1',
            'title': 'Nu online',
            'body': 'De bieren staan online.',
            'scheduled_for': timezone.now().isoformat(),
        })
        self.assertEqual(response.status_code, 201)
        broadcast = Broadcast.objects.get(pk=response.json()['id'])
        self.assertEqual(broadcast.url, '/')
        self.assertEqual(broadcast.kind, 'announcement')
        self.assertEqual(broadcast.audience, Broadcast.AUDIENCE_PUSH_ONLY)

    def test_past_scheduled_for_is_accepted(self):
        """A time in the past means 'send on the next poller tick'."""
        from unittest.mock import patch

        from .tasks import process_scheduled_broadcasts

        past = timezone.now() - timezone.timedelta(minutes=10)
        response = self._post(
            UPSERT_URL, upsert_payload(scheduled_for=past.isoformat()))
        self.assertEqual(response.status_code, 201)
        broadcast = Broadcast.objects.get(pk=response.json()['id'])
        self.assertEqual(broadcast.status, Broadcast.STATUS_SCHEDULED)

        with patch('notifications.tasks.send_broadcast.delay') as mock_delay:
            result = process_scheduled_broadcasts()
        self.assertEqual(result, {'queued': 1})
        mock_delay.assert_called_once_with(broadcast.pk)

    # --- upsert: update ------------------------------------------------

    def test_repush_updates_in_place(self):
        created = self._post(UPSERT_URL, upsert_payload()).json()
        later = timezone.now() + timezone.timedelta(hours=3)

        response = self._post(UPSERT_URL, upsert_payload(
            title='Drop verzet naar 20:00',
            body='Nieuwe tijd.',
            url='/loyalty',
            audience='all',
            scheduled_for=later.isoformat(),
        ))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['status'], 'updated')
        self.assertEqual(data['id'], created['id'])

        self.assertEqual(Broadcast.objects.count(), 1)
        broadcast = Broadcast.objects.get(pk=created['id'])
        self.assertEqual(broadcast.title, 'Drop verzet naar 20:00')
        self.assertEqual(broadcast.body, 'Nieuwe tijd.')
        self.assertEqual(broadcast.url, '/loyalty')
        self.assertEqual(broadcast.audience, Broadcast.AUDIENCE_ALL)
        self.assertEqual(broadcast.status, Broadcast.STATUS_SCHEDULED)

    def test_second_external_ref_creates_a_second_broadcast(self):
        self._post(UPSERT_URL, upsert_payload())
        response = self._post(
            UPSERT_URL, upsert_payload(external_ref='hob:drop:other'))
        self.assertEqual(response.status_code, 201)
        self.assertEqual(Broadcast.objects.count(), 2)

    def test_cancelled_broadcast_is_revived_by_a_repush(self):
        created = self._post(UPSERT_URL, upsert_payload()).json()
        self._post(CANCEL_URL, {'external_ref': upsert_payload()['external_ref']})

        response = self._post(UPSERT_URL, upsert_payload())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'updated')
        broadcast = Broadcast.objects.get(pk=created['id'])
        self.assertEqual(broadcast.status, Broadcast.STATUS_SCHEDULED)
        self.assertTrue(broadcast.send_now)

    # --- upsert: immutability -------------------------------------------

    def test_already_sent_is_never_rewritten(self):
        created = self._post(UPSERT_URL, upsert_payload()).json()
        Broadcast.objects.filter(pk=created['id']).update(
            status=Broadcast.STATUS_SENT, sent_at=timezone.now())

        response = self._post(
            UPSERT_URL, upsert_payload(title='Te laat', body='Te laat'))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['status'], 'already_sent')
        self.assertEqual(data['id'], created['id'])

        broadcast = Broadcast.objects.get(pk=created['id'])
        self.assertEqual(broadcast.title, 'Over een uur: de drop')
        self.assertEqual(broadcast.status, Broadcast.STATUS_SENT)

    def test_sending_is_never_rewritten(self):
        created = self._post(UPSERT_URL, upsert_payload()).json()
        Broadcast.objects.filter(pk=created['id']).update(
            status=Broadcast.STATUS_SENDING)

        response = self._post(UPSERT_URL, upsert_payload(title='Te laat'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'already_sent')
        self.assertEqual(
            Broadcast.objects.get(pk=created['id']).title,
            'Over een uur: de drop',
        )

    # --- upsert: validation ---------------------------------------------

    def test_validation_errors(self):
        cases = [
            ({'external_ref': ''}, 'external_ref'),
            ({'external_ref': 'x' * 101}, 'external_ref'),
            ({'title': ''}, 'title'),
            ({'body': ''}, 'body'),
            ({'kind': 'nonsense'}, 'kind'),
            # 'selected' needs a recipient list this API cannot carry.
            ({'audience': 'selected'}, 'audience'),
            ({'audience': 'nonsense'}, 'audience'),
            ({'scheduled_for': None}, 'scheduled_for'),
            ({'scheduled_for': 'vrijdagavond'}, 'scheduled_for'),
            ({'scheduled_for': '2026-12-12T19:00:00'}, 'timezone'),
            ({'title': 123}, 'title'),
        ]
        for overrides, needle in cases:
            with self.subTest(**{k: str(v)[:20] for k, v in overrides.items()}):
                response = self._post(UPSERT_URL, upsert_payload(**overrides))
                self.assertEqual(response.status_code, 400)
                self.assertIn(needle, response.json()['error'])
        self.assertFalse(Broadcast.objects.exists())

    def test_overlong_copy_is_trimmed_not_refused(self):
        response = self._post(UPSERT_URL, upsert_payload(title='t' * 200))
        self.assertEqual(response.status_code, 201)
        broadcast = Broadcast.objects.get(pk=response.json()['id'])
        self.assertEqual(len(broadcast.title), 120)

    # --- cancel ----------------------------------------------------------

    def test_cancel_a_scheduled_broadcast(self):
        created = self._post(UPSERT_URL, upsert_payload()).json()

        response = self._post(
            CANCEL_URL, {'external_ref': created['external_ref']})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'cancelled')

        broadcast = Broadcast.objects.get(pk=created['id'])
        self.assertEqual(broadcast.status, Broadcast.STATUS_CANCELLED)
        self.assertFalse(broadcast.send_now)

    def test_cancelled_broadcast_is_not_picked_up_by_the_poller(self):
        from unittest.mock import patch

        from .tasks import process_scheduled_broadcasts

        past = timezone.now() - timezone.timedelta(minutes=10)
        created = self._post(
            UPSERT_URL, upsert_payload(scheduled_for=past.isoformat())).json()
        self._post(CANCEL_URL, {'external_ref': created['external_ref']})

        with patch('notifications.tasks.send_broadcast.delay') as mock_delay:
            result = process_scheduled_broadcasts()
        self.assertEqual(result, {'queued': 0})
        mock_delay.assert_not_called()

    def test_cancel_is_idempotent(self):
        created = self._post(UPSERT_URL, upsert_payload()).json()
        self._post(CANCEL_URL, {'external_ref': created['external_ref']})

        response = self._post(
            CANCEL_URL, {'external_ref': created['external_ref']})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'noop')

    def test_cancel_unknown_ref_is_a_noop(self):
        response = self._post(CANCEL_URL, {'external_ref': 'hob:never:existed'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'noop')

    def test_cancel_an_already_sent_broadcast_reports_already_sent(self):
        created = self._post(UPSERT_URL, upsert_payload()).json()
        Broadcast.objects.filter(pk=created['id']).update(
            status=Broadcast.STATUS_SENT, sent_at=timezone.now())

        response = self._post(
            CANCEL_URL, {'external_ref': created['external_ref']})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'already_sent')
        self.assertEqual(
            Broadcast.objects.get(pk=created['id']).status,
            Broadcast.STATUS_SENT,
        )

    def test_cancel_requires_an_external_ref(self):
        response = self._post(CANCEL_URL, {})
        self.assertEqual(response.status_code, 400)
        self.assertIn('external_ref', response.json()['error'])

    # --- admin-authored rows stay unaffected -----------------------------

    def test_admin_broadcasts_keep_a_null_external_ref(self):
        """unique() must tolerate many admin rows with no ref at all."""
        for i in range(3):
            Broadcast.objects.create(title=f'Handmatig {i}', body='x')
        self.assertEqual(
            Broadcast.objects.filter(external_ref__isnull=True).count(), 3)
