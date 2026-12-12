"""
Tests for the service community API (/api/service/community/) — hob's
"sales held in app groups" surface: group roster + chronological group-chat
transcript for a date range (both GET), plus posting a prepared beer
announcement into a group as normal GroupMessages (the one POST endpoint).

Auth for the GET endpoints mirrors /api/service/loyalty/ (same shared
secret, same X-Signature header, same sha256=<hex>/compare_digest check) but
signs the raw QUERY STRING instead of the POST body, since these endpoints
are GET with query-string filters. See
community/service_api.py:verify_service_hmac_get for the deviation note —
flagged to the caller, not invented in secret.

The POST endpoint (announce) uses the original, unmodified convention —
signs the raw POST body — via verify_service_hmac_post.
"""
import hashlib
import hmac
import json
from datetime import datetime, timezone as dt_timezone

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from .models import CommunityProfile, Group, GroupMembership, GroupMessage

User = get_user_model()
SECRET = 'test-secret'

GROUPS_URL = '/api/service/community/groups/'


def messages_url(group_id):
    return f'/api/service/community/groups/{group_id}/messages/'


def announce_url(group_id):
    return f'/api/service/community/groups/{group_id}/announce/'


def sign(query_string: str, secret: str = SECRET) -> str:
    return 'sha256=' + hmac.new(
        secret.encode(), query_string.encode(), hashlib.sha256
    ).hexdigest()


def sign_body(body: bytes, secret: str = SECRET) -> str:
    return 'sha256=' + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def make_user(tag, **extra):
    defaults = dict(
        username=f'svc_{tag}', email=f'{tag}@example.com',
        password='test-pass-123', first_name=tag.capitalize(),
    )
    defaults.update(extra)
    return User.objects.create_user(**defaults)


def set_created_at(message, dt):
    """Backdate an auto_now_add field (queryset UPDATE, no signals)."""
    GroupMessage.objects.filter(pk=message.pk).update(created_at=dt)
    message.refresh_from_db()
    return message


def today_local_iso():
    return timezone.localtime(timezone.now()).date().isoformat()


@override_settings(SERVICE_API_HMAC_SECRET=SECRET)
class ServiceCommunityApiTests(TestCase):
    def _get(self, url, secret=SECRET):
        path, _, query = url.partition('?')
        response = self.client.get(
            url, **{'HTTP_X_SIGNATURE': sign(query, secret)}
        )
        return response

    # --- auth plumbing (shared decorator, sanity checks only) ----------

    def test_missing_signature_rejected(self):
        response = self.client.get(GROUPS_URL)
        self.assertEqual(response.status_code, 403)

    def test_bad_signature_rejected(self):
        response = self._get(GROUPS_URL, secret='wrong')
        self.assertEqual(response.status_code, 403)

    @override_settings(SERVICE_API_HMAC_SECRET='')
    def test_unconfigured_api_disabled(self):
        response = self._get(GROUPS_URL)
        self.assertEqual(response.status_code, 503)

    def test_post_rejected(self):
        response = self.client.post(
            GROUPS_URL, {}, **{'HTTP_X_SIGNATURE': sign('')}
        )
        self.assertEqual(response.status_code, 405)

    # --- groups list -----------------------------------------------------

    def test_groups_list_member_count_and_active_only(self):
        group = Group.objects.create(name='Barrel Aged Society')
        for i in range(3):
            GroupMembership.objects.create(group=group, user=make_user(f'm{i}'))

        inactive = Group.objects.create(name='Retired', is_active=False)
        GroupMembership.objects.create(group=inactive, user=make_user('m_inactive'))

        response = self._get(GROUPS_URL)
        self.assertEqual(response.status_code, 200)
        data = response.json()

        ids = [g['id'] for g in data['groups']]
        self.assertIn(group.id, ids)
        self.assertNotIn(inactive.id, ids)

        payload = next(g for g in data['groups'] if g['id'] == group.id)
        self.assertEqual(payload['member_count'], 3)
        self.assertTrue(payload['is_active'])
        self.assertEqual(set(payload.keys()), {'id', 'name', 'member_count', 'is_active'})

    def test_groups_list_zero_members(self):
        group = Group.objects.create(name='Empty')
        response = self._get(GROUPS_URL)
        data = response.json()
        payload = next(g for g in data['groups'] if g['id'] == group.id)
        self.assertEqual(payload['member_count'], 0)

    # --- messages: day-boundary ------------------------------------------

    def test_day_boundary_amsterdam_local_winter(self):
        """end=2026-12-11: a message at 22:45 UTC (23:45 CET, same local
        day) must be INCLUDED; one at 23:30 UTC (00:30 CET next local day)
        must be EXCLUDED, even though both are on 2026-12-11 in UTC."""
        group = Group.objects.create(name='Sale group')
        sender = make_user('sender')
        GroupMembership.objects.create(group=group, user=sender)

        early = set_created_at(
            GroupMessage.objects.create(group=group, sender=sender, content='early'),
            datetime(2026, 12, 10, 12, 0, tzinfo=dt_timezone.utc),
        )
        late_but_same_local_day = set_created_at(
            GroupMessage.objects.create(group=group, sender=sender, content='late-but-in-range'),
            datetime(2026, 12, 11, 22, 45, tzinfo=dt_timezone.utc),
        )
        rolled_into_next_local_day = set_created_at(
            GroupMessage.objects.create(group=group, sender=sender, content='rolled-over'),
            datetime(2026, 12, 11, 23, 30, tzinfo=dt_timezone.utc),
        )

        response = self._get(
            messages_url(group.id) + '?start=2026-12-10&end=2026-12-11'
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['count'], 2)
        contents = [m['content'] for m in data['results']]
        self.assertEqual(contents, ['early', 'late-but-in-range'])
        self.assertNotIn('rolled-over', contents)
        # offset present and correct for winter (CET = +01:00)
        self.assertTrue(data['results'][0]['created_at'].endswith('+01:00'))
        self.assertTrue(data['results'][1]['created_at'].endswith('+01:00'))

    # --- messages: pagination ---------------------------------------------

    def test_pagination_math(self):
        group = Group.objects.create(name='Pagination group')
        sender = make_user('paginator')
        GroupMembership.objects.create(group=group, user=sender)
        GroupMessage.objects.bulk_create([
            GroupMessage(group=group, sender=sender, content=f'msg{i}')
            for i in range(505)
        ])
        today = today_local_iso()
        base = messages_url(group.id) + f'?start={today}&end={today}'

        data1 = self._get(base + '&page=1').json()
        self.assertEqual(data1['count'], 505)
        self.assertEqual(data1['pages'], 2)
        self.assertEqual(len(data1['results']), 500)

        data2 = self._get(base + '&page=2').json()
        self.assertEqual(data2['count'], 505)
        self.assertEqual(len(data2['results']), 5)

        # Page past the end: graceful empty results, not an error.
        data3 = self._get(base + '&page=3').json()
        self.assertEqual(data3['results'], [])

        # Missing/invalid page defaults to 1.
        data_default = self._get(base).json()
        self.assertEqual(data_default['page'], 1)
        self.assertEqual(len(data_default['results']), 500)

        data_bad_page = self._get(base + '&page=not-a-number').json()
        self.assertEqual(data_bad_page['page'], 1)

    def test_messages_ordered_chronologically(self):
        group = Group.objects.create(name='Order group')
        sender = make_user('orderer')
        GroupMembership.objects.create(group=group, user=sender)
        m1 = set_created_at(
            GroupMessage.objects.create(group=group, sender=sender, content='first'),
            datetime(2026, 11, 1, 10, 0, tzinfo=dt_timezone.utc),
        )
        m2 = set_created_at(
            GroupMessage.objects.create(group=group, sender=sender, content='second'),
            datetime(2026, 11, 1, 11, 0, tzinfo=dt_timezone.utc),
        )
        response = self._get(messages_url(group.id) + '?start=2026-11-01&end=2026-11-01')
        contents = [m['content'] for m in response.json()['results']]
        self.assertEqual(contents, ['first', 'second'])

    # --- messages: validation --------------------------------------------

    def test_missing_start_or_end_400(self):
        group = Group.objects.create(name='V1')
        for qs in ['', '?start=2026-01-01', '?end=2026-01-01']:
            response = self._get(messages_url(group.id) + qs)
            self.assertEqual(response.status_code, 400, qs)
            self.assertIn('error', response.json())

    def test_invalid_date_400(self):
        group = Group.objects.create(name='V2')
        response = self._get(
            messages_url(group.id) + '?start=not-a-date&end=2026-01-02'
        )
        self.assertEqual(response.status_code, 400)

    def test_end_before_start_400(self):
        group = Group.objects.create(name='V3')
        response = self._get(
            messages_url(group.id) + '?start=2026-01-10&end=2026-01-01'
        )
        self.assertEqual(response.status_code, 400)

    def test_range_too_long_400(self):
        group = Group.objects.create(name='V4')
        response = self._get(
            messages_url(group.id) + '?start=2026-01-01&end=2026-04-10'
        )
        self.assertEqual(response.status_code, 400)

    def test_range_of_exactly_62_days_allowed(self):
        group = Group.objects.create(name='V5')
        response = self._get(
            # 2026-01-01 .. 2026-03-03 inclusive = 62 days
            messages_url(group.id) + '?start=2026-01-01&end=2026-03-03'
        )
        self.assertEqual(response.status_code, 200)

    def test_unknown_group_404(self):
        response = self._get(
            messages_url(999999) + '?start=2026-01-01&end=2026-01-02'
        )
        self.assertEqual(response.status_code, 404)

    # --- messages: sender payload shape -----------------------------------

    def test_sender_payload_shape_and_no_last_error_leak(self):
        group = Group.objects.create(name='Shape group')
        sender = make_user('shapey', phone='0612345678')
        sender.phone_e164 = '+31612345678'
        sender.shopify_customer_id = 'gid://shopify/Customer/123'
        sender.shopify_link_last_error = 'duplicate:999'  # must never leak
        sender.is_staff = True
        sender.save()
        GroupMembership.objects.create(group=group, user=sender)
        GroupMessage.objects.create(group=group, sender=sender, content='hi')

        today = today_local_iso()
        response = self._get(
            messages_url(group.id) + f'?start={today}&end={today}'
        )
        self.assertEqual(response.status_code, 200)
        body_text = response.content.decode()
        self.assertNotIn('shopify_link_last_error', body_text)
        self.assertNotIn('duplicate:999', body_text)

        sender_payload = response.json()['results'][0]['sender']
        self.assertEqual(sender_payload['app_user_id'], sender.id)
        self.assertEqual(sender_payload['phone_e164'], '+31612345678')
        self.assertEqual(
            sender_payload['shopify_customer_id'], 'gid://shopify/Customer/123'
        )
        self.assertEqual(sender_payload['link_status'], 'linked')
        self.assertTrue(sender_payload['is_staff'])
        self.assertEqual(sender_payload['email'], sender.email)
        self.assertEqual(sender_payload['first_name'], sender.first_name)
        self.assertEqual(sender_payload['last_name'], sender.last_name)
        self.assertNotIn('shopify_link_last_error', sender_payload)

    def test_display_name_from_profile_when_set(self):
        group = Group.objects.create(name='Profile group')
        sender = make_user('profuser')
        sender.community_profile.display_name = 'BeerBaron'
        sender.community_profile.save()
        GroupMessage.objects.create(group=group, sender=sender, content='hi')

        today = today_local_iso()
        response = self._get(messages_url(group.id) + f'?start={today}&end={today}')
        sender_payload = response.json()['results'][0]['sender']
        self.assertEqual(sender_payload['display_name'], 'BeerBaron')

    def test_display_name_falls_back_without_profile(self):
        group = Group.objects.create(name='No profile group')
        sender = make_user('noprof')
        CommunityProfile.objects.filter(user=sender).delete()
        GroupMessage.objects.create(group=group, sender=sender, content='hi')

        today = today_local_iso()
        response = self._get(messages_url(group.id) + f'?start={today}&end={today}')
        sender_payload = response.json()['results'][0]['sender']
        self.assertEqual(sender_payload['display_name'], 'Noprof')

    def test_unlinked_sender_shopify_customer_id_empty_string(self):
        group = Group.objects.create(name='Unlinked group')
        sender = make_user('unlinked')
        self.assertFalse(sender.shopify_customer_id)
        GroupMessage.objects.create(group=group, sender=sender, content='hi')

        today = today_local_iso()
        response = self._get(messages_url(group.id) + f'?start={today}&end={today}')
        sender_payload = response.json()['results'][0]['sender']
        self.assertEqual(sender_payload['shopify_customer_id'], '')
        self.assertEqual(sender_payload['phone_e164'], '')

    # --- query count guard -------------------------------------------------

    def test_messages_query_count_is_constant(self):
        group = Group.objects.create(name='Query count group')
        sender = make_user('qc_sender')
        GroupMembership.objects.create(group=group, user=sender)
        GroupMessage.objects.bulk_create([
            GroupMessage(group=group, sender=sender, content=f'm{i}')
            for i in range(3)
        ])
        today = today_local_iso()
        url = messages_url(group.id) + f'?start={today}&end={today}'

        with CaptureQueriesContext(connection) as ctx:
            response = self._get(url)
        self.assertEqual(response.status_code, 200)
        small_count = len(ctx)

        other_senders = [make_user(f'qc_other{i}') for i in range(5)]
        GroupMessage.objects.bulk_create([
            GroupMessage(group=group, sender=other_senders[i % 5], content=f'n{i}')
            for i in range(20)
        ])

        with CaptureQueriesContext(connection) as ctx:
            response = self._get(url)
        self.assertEqual(response.status_code, 200)
        large_count = len(ctx)

        self.assertEqual(
            small_count, large_count,
            f'messages/ query count scales with rows ({small_count} -> {large_count})',
        )


@override_settings(SERVICE_API_HMAC_SECRET=SECRET)
class ServiceCommunityAnnounceApiTests(TestCase):
    """POST /api/service/community/groups/<id>/announce/ — signs the raw
    POST body (verify_service_hmac_post), not the query string."""

    def _post(self, url, payload, secret=SECRET, sign_with=None):
        body = json.dumps(payload).encode('utf-8')
        signature = sign_body(sign_with if sign_with is not None else body, secret)
        return self.client.post(
            url, data=body, content_type='application/json',
            **{'HTTP_X_SIGNATURE': signature},
        )

    def _staff_sender(self, tag='staffer'):
        return make_user(tag, is_staff=True)

    # --- auth plumbing ----------------------------------------------------

    def test_missing_signature_rejected(self):
        group = Group.objects.create(name='Announce group')
        sender = self._staff_sender()
        response = self.client.post(
            announce_url(group.id),
            data=json.dumps({
                'sender_app_user_id': sender.id,
                'messages': [{'content': 'hello'}],
            }).encode('utf-8'),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(GroupMessage.objects.count(), 0)

    def test_bad_signature_rejected(self):
        group = Group.objects.create(name='Announce group')
        sender = self._staff_sender()
        response = self._post(
            announce_url(group.id),
            {'sender_app_user_id': sender.id, 'messages': [{'content': 'hello'}]},
            secret='wrong',
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(GroupMessage.objects.count(), 0)

    def test_signature_is_over_body_not_query_string(self):
        """Signing the (empty) query string instead of the body must fail —
        this endpoint uses the POST-body convention, not the GET one."""
        group = Group.objects.create(name='Announce group')
        sender = self._staff_sender()
        body = json.dumps({
            'sender_app_user_id': sender.id,
            'messages': [{'content': 'hello'}],
        }).encode('utf-8')
        response = self.client.post(
            announce_url(group.id), data=body, content_type='application/json',
            HTTP_X_SIGNATURE=sign(''),
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(GroupMessage.objects.count(), 0)

    @override_settings(SERVICE_API_HMAC_SECRET='')
    def test_unconfigured_api_disabled(self):
        group = Group.objects.create(name='Announce group')
        response = self._post(
            announce_url(group.id),
            {'sender_app_user_id': 1, 'messages': [{'content': 'hello'}]},
        )
        self.assertEqual(response.status_code, 503)

    def test_get_rejected(self):
        group = Group.objects.create(name='Announce group')
        response = self.client.get(
            announce_url(group.id), HTTP_X_SIGNATURE=sign_body(b'')
        )
        self.assertEqual(response.status_code, 405)

    # --- sender / group checks ---------------------------------------------

    def test_non_staff_sender_forbidden_and_nothing_created(self):
        group = Group.objects.create(name='Announce group')
        sender = make_user('regular')  # is_staff defaults False
        response = self._post(
            announce_url(group.id),
            {'sender_app_user_id': sender.id, 'messages': [{'content': 'hello'}]},
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(GroupMessage.objects.count(), 0)

    def test_unknown_sender_400(self):
        group = Group.objects.create(name='Announce group')
        response = self._post(
            announce_url(group.id),
            {'sender_app_user_id': 999999, 'messages': [{'content': 'hello'}]},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(GroupMessage.objects.count(), 0)

    def test_unknown_group_404(self):
        sender = self._staff_sender()
        response = self._post(
            announce_url(999999),
            {'sender_app_user_id': sender.id, 'messages': [{'content': 'hello'}]},
        )
        self.assertEqual(response.status_code, 404)

    def test_inactive_group_404(self):
        group = Group.objects.create(name='Retired', is_active=False)
        sender = self._staff_sender()
        response = self._post(
            announce_url(group.id),
            {'sender_app_user_id': sender.id, 'messages': [{'content': 'hello'}]},
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(GroupMessage.objects.count(), 0)

    def test_sender_need_not_be_a_group_member(self):
        """Staff announcements may go to any active group; the sender does
        not need a GroupMembership row."""
        group = Group.objects.create(name='Announce group')
        sender = self._staff_sender()
        self.assertFalse(
            GroupMembership.objects.filter(group=group, user=sender).exists()
        )
        response = self._post(
            announce_url(group.id),
            {'sender_app_user_id': sender.id, 'messages': [{'content': 'hello'}]},
        )
        self.assertEqual(response.status_code, 201)

    # --- messages validation ------------------------------------------------

    def test_empty_messages_list_400(self):
        group = Group.objects.create(name='Announce group')
        sender = self._staff_sender()
        response = self._post(
            announce_url(group.id),
            {'sender_app_user_id': sender.id, 'messages': []},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(GroupMessage.objects.count(), 0)

    def test_missing_messages_400(self):
        group = Group.objects.create(name='Announce group')
        sender = self._staff_sender()
        response = self._post(
            announce_url(group.id), {'sender_app_user_id': sender.id},
        )
        self.assertEqual(response.status_code, 400)

    def test_too_many_messages_400(self):
        group = Group.objects.create(name='Announce group')
        sender = self._staff_sender()
        response = self._post(
            announce_url(group.id),
            {
                'sender_app_user_id': sender.id,
                'messages': [{'content': f'm{i}'} for i in range(61)],
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(GroupMessage.objects.count(), 0)

    def test_exactly_60_messages_allowed(self):
        group = Group.objects.create(name='Announce group')
        sender = self._staff_sender()
        response = self._post(
            announce_url(group.id),
            {
                'sender_app_user_id': sender.id,
                'messages': [{'content': f'm{i}'} for i in range(60)],
            },
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(GroupMessage.objects.count(), 60)

    def test_blank_content_400_atomic(self):
        """A blank content anywhere in the batch (here: last item) must
        fail the whole request and create nothing — not just skip that one."""
        group = Group.objects.create(name='Announce group')
        sender = self._staff_sender()
        response = self._post(
            announce_url(group.id),
            {
                'sender_app_user_id': sender.id,
                'messages': [
                    {'content': 'good one'},
                    {'content': '   '},
                ],
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(GroupMessage.objects.count(), 0)

    def test_missing_content_400(self):
        group = Group.objects.create(name='Announce group')
        sender = self._staff_sender()
        response = self._post(
            announce_url(group.id),
            {'sender_app_user_id': sender.id, 'messages': [{'beer_title': 'IPA'}]},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(GroupMessage.objects.count(), 0)

    def test_content_too_long_400_atomic(self):
        group = Group.objects.create(name='Announce group')
        sender = self._staff_sender()
        response = self._post(
            announce_url(group.id),
            {
                'sender_app_user_id': sender.id,
                'messages': [
                    {'content': 'fits fine'},
                    {'content': 'x' * 1001},
                ],
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(GroupMessage.objects.count(), 0)

    def test_content_of_exactly_1000_chars_allowed(self):
        group = Group.objects.create(name='Announce group')
        sender = self._staff_sender()
        response = self._post(
            announce_url(group.id),
            {
                'sender_app_user_id': sender.id,
                'messages': [{'content': 'x' * 1000}],
            },
        )
        self.assertEqual(response.status_code, 201)

    # --- happy path -----------------------------------------------------

    def test_happy_path_creates_messages_in_order_with_fields(self):
        group = Group.objects.create(name='Announce group')
        sender = self._staff_sender('announcer')
        payload = {
            'sender_app_user_id': sender.id,
            'messages': [
                {
                    'content': 'A | Brouwerij X - Saison',
                    'beer_id': 'bx-1',
                    'beer_title': 'Saison Dupont',
                    'beer_image_url': 'https://cdn.shopify.com/a.jpg',
                    'beer_style': 'Saison',
                },
                {'content': 'B | Brouwerij Y - Stout'},
            ],
        }
        response = self._post(announce_url(group.id), payload)
        self.assertEqual(response.status_code, 201)
        data = response.json()

        self.assertEqual(data['group'], {'id': group.id, 'name': group.name})
        self.assertEqual(len(data['created']), 2)
        for entry in data['created']:
            self.assertIn('id', entry)
            self.assertIn('created_at', entry)

        messages = list(GroupMessage.objects.filter(group=group).order_by('id'))
        self.assertEqual(len(messages), 2)
        self.assertEqual(messages[0].content, 'A | Brouwerij X - Saison')
        self.assertEqual(messages[0].sender_id, sender.id)
        self.assertEqual(messages[0].beer_id, 'bx-1')
        self.assertEqual(messages[0].beer_title, 'Saison Dupont')
        self.assertEqual(messages[0].beer_image_url, 'https://cdn.shopify.com/a.jpg')
        self.assertEqual(messages[0].beer_style, 'Saison')
        self.assertEqual(messages[1].content, 'B | Brouwerij Y - Stout')
        self.assertEqual(messages[1].sender_id, sender.id)
        self.assertEqual(messages[1].beer_id, '')
        self.assertEqual(messages[1].beer_title, '')
        self.assertEqual(messages[1].beer_image_url, '')
        self.assertEqual(messages[1].beer_style, '')
        # Order preserved: ids increase in request order.
        self.assertLess(messages[0].id, messages[1].id)

    def test_happy_path_messages_visible_via_group_messages_api(self):
        """Announced messages are normal GroupMessages: they show up through
        the existing GET transcript endpoint afterwards."""
        group = Group.objects.create(name='Announce group')
        sender = self._staff_sender('visible')
        response = self._post(
            announce_url(group.id),
            {
                'sender_app_user_id': sender.id,
                'messages': [{'content': 'visible announcement'}],
            },
        )
        self.assertEqual(response.status_code, 201)

        today = today_local_iso()
        get_response = self.client.get(
            messages_url(group.id) + f'?start={today}&end={today}',
            HTTP_X_SIGNATURE=sign(f'start={today}&end={today}'),
        )
        self.assertEqual(get_response.status_code, 200)
        contents = [m['content'] for m in get_response.json()['results']]
        self.assertIn('visible announcement', contents)
        sender_payload = next(
            m['sender'] for m in get_response.json()['results']
            if m['content'] == 'visible announcement'
        )
        self.assertEqual(sender_payload['app_user_id'], sender.id)
        self.assertTrue(sender_payload['is_staff'])
