from datetime import date, timedelta
from unittest.mock import MagicMock, patch

import requests
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

User = get_user_model()


def years_ago(years: int, today: date = None) -> date:
    """A birthdate exactly `years` years ago (29 Feb falls back to 28 Feb)."""
    today = today or timezone.localdate()
    try:
        return today.replace(year=today.year - years)
    except ValueError:
        return today.replace(year=today.year - years, day=28)


class BirthdateRegistrationTests(APITestCase):
    """Under-18 is blocked at registration, birthdate stays optional."""

    def setUp(self):
        self.url = reverse('register')
        # RegisterView reaches out to Shopify; never in tests.
        patcher = patch('users.views.ShopifyService')
        self.mock_shopify = patcher.start()
        self.addCleanup(patcher.stop)
        self.mock_shopify.return_value.link_customer_to_user.return_value = False

    def _payload(self, **overrides):
        payload = {
            'email': 'newuser@example.com',
            'password': 'SuperSecret123!',
            'password_confirm': 'SuperSecret123!',
            'first_name': 'New',
            'last_name': 'User',
        }
        payload.update(overrides)
        return payload

    def test_registration_without_birthdate_still_works(self):
        """Existing clients that never send a birthdate must keep working."""
        response = self.client.post(self.url, self._payload(), format='json')

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        user = User.objects.get(email='newuser@example.com')
        self.assertIsNone(user.birthdate)
        self.assertIsNone(user.birthdate_set_at)

    def test_registration_with_valid_birthdate(self):
        birthdate = years_ago(30)
        response = self.client.post(
            self.url, self._payload(birthdate=birthdate.isoformat()), format='json'
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        user = User.objects.get(email='newuser@example.com')
        self.assertEqual(user.birthdate, birthdate)
        self.assertIsNotNone(user.birthdate_set_at)

    def test_registration_rejects_under_18(self):
        """We sell alcohol: an under-18 date fails validation outright."""
        response = self.client.post(
            self.url, self._payload(birthdate=years_ago(17).isoformat()), format='json'
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('birthdate', response.data)
        self.assertIn('18', str(response.data['birthdate']))
        self.assertFalse(User.objects.filter(email='newuser@example.com').exists())

    def test_registration_rejects_birthdate_one_day_short_of_18(self):
        almost_18 = years_ago(18) + timedelta(days=1)
        response = self.client.post(
            self.url, self._payload(birthdate=almost_18.isoformat()), format='json'
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(User.objects.filter(email='newuser@example.com').exists())

    def test_registration_accepts_exactly_18_today(self):
        response = self.client.post(
            self.url, self._payload(birthdate=years_ago(18).isoformat()), format='json'
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)


class BirthdateEndpointTests(APITestCase):
    """PATCH /api/users/me/birthdate/"""

    def setUp(self):
        self.user = User.objects.create_user(
            username='tester@example.com',
            email='tester@example.com',
            password='SuperSecret123!',
        )
        self.client.force_authenticate(user=self.user)
        self.url = reverse('user_birthdate')

    def test_requires_authentication(self):
        self.client.force_authenticate(user=None)
        response = self.client.patch(self.url, {'birthdate': '1990-01-01'}, format='json')
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_sets_birthdate_and_timestamp(self):
        birthdate = years_ago(30)
        response = self.client.patch(
            self.url, {'birthdate': birthdate.isoformat()}, format='json'
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['birthdate'], birthdate.isoformat())
        # Set-once: the very act of setting it locks it.
        self.assertTrue(response.data['birthdate_locked'])

        self.user.refresh_from_db()
        self.assertEqual(self.user.birthdate, birthdate)
        self.assertIsNotNone(self.user.birthdate_set_at)

    def test_rejects_under_18(self):
        response = self.client.patch(
            self.url, {'birthdate': years_ago(17).isoformat()}, format='json'
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('18', str(response.data['birthdate']))
        self.user.refresh_from_db()
        self.assertIsNone(self.user.birthdate)

    def test_rejects_future_date(self):
        future = timezone.localdate() + timedelta(days=1)
        response = self.client.patch(self.url, {'birthdate': future.isoformat()}, format='json')

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('future', str(response.data['birthdate']).lower())

    def test_rejects_implausible_age(self):
        response = self.client.patch(
            self.url, {'birthdate': years_ago(130).isoformat()}, format='json'
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_rejects_unparseable_date(self):
        response = self.client.patch(self.url, {'birthdate': 'not-a-date'}, format='json')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_can_only_be_set_once(self):
        """Set-once: changes go through us (Django admin), not the app."""
        first, second = years_ago(30), years_ago(31)

        self.client.patch(self.url, {'birthdate': first.isoformat()}, format='json')
        response = self.client.patch(self.url, {'birthdate': second.isoformat()}, format='json')

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.user.refresh_from_db()
        self.assertEqual(self.user.birthdate, first)

    def test_locked_when_birthdate_arrived_via_registration(self):
        """A birthdate supplied at registration counts as the one set."""
        self.user.birthdate = years_ago(30)
        self.user.save(update_fields=['birthdate'])

        response = self.client.patch(
            self.url, {'birthdate': years_ago(40).isoformat()}, format='json'
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)


class UserSerializerBirthdateTests(APITestCase):
    """birthdate/birthdate_locked exposure on /api/users/me/"""

    def setUp(self):
        self.user = User.objects.create_user(
            username='me@example.com',
            email='me@example.com',
            password='SuperSecret123!',
            birthdate=years_ago(30),
        )
        self.client.force_authenticate(user=self.user)
        self.url = reverse('user_me')

    def test_me_exposes_birthdate_and_lock_state(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['birthdate'], self.user.birthdate.isoformat())
        # Set-once: having a birthdate at all means it is locked.
        self.assertTrue(response.data['birthdate_locked'])

    def test_me_reports_unlocked_without_a_birthdate(self):
        self.user.birthdate = None
        self.user.save(update_fields=['birthdate'])

        response = self.client.get(self.url)
        self.assertFalse(response.data['birthdate_locked'])

    def test_me_patch_cannot_bypass_the_lock(self):
        """birthdate is read-only on /users/me/ so the lock cannot be sidestepped."""
        original = self.user.birthdate

        response = self.client.patch(
            self.url, {'birthdate': years_ago(40).isoformat()}, format='json'
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.user.refresh_from_db()
        self.assertEqual(self.user.birthdate, original)


class LastActiveTests(APITestCase):
    """last_active_at powers 'has not visited in N days' segments."""

    def setUp(self):
        self.user = User.objects.create_user(
            username='active@example.com',
            email='active@example.com',
            password='SuperSecret123!',
        )

    def test_starts_empty(self):
        self.assertIsNone(self.user.last_active_at)

    def test_touch_sets_it(self):
        wrote = self.user.touch_last_active()

        self.assertTrue(wrote)
        self.user.refresh_from_db()
        self.assertIsNotNone(self.user.last_active_at)

    def test_touch_is_throttled(self):
        """A chatty session must not cost one UPDATE per request."""
        self.user.touch_last_active()
        first = self.user.last_active_at

        wrote = self.user.touch_last_active()

        self.assertFalse(wrote)
        self.user.refresh_from_db()
        self.assertEqual(self.user.last_active_at, first)

    def test_touch_writes_again_once_the_window_has_passed(self):
        from users.models import LAST_ACTIVE_THROTTLE

        stale = timezone.now() - LAST_ACTIVE_THROTTLE - timedelta(minutes=1)
        User.objects.filter(pk=self.user.pk).update(last_active_at=stale)
        self.user.refresh_from_db()

        wrote = self.user.touch_last_active()

        self.assertTrue(wrote)
        self.user.refresh_from_db()
        self.assertGreater(self.user.last_active_at, stale)

    def test_touch_does_not_disturb_other_fields(self):
        """The UPDATE must touch exactly one column."""
        User.objects.filter(pk=self.user.pk).update(first_name='Written elsewhere')

        self.user.touch_last_active()

        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, 'Written elsewhere')

    def test_tracker_updates_last_active(self):
        from analytics.tracker import track

        track('orders_view', user=self.user)

        self.user.refresh_from_db()
        self.assertIsNotNone(self.user.last_active_at)

    def test_tracker_tolerates_no_user(self):
        from analytics.tracker import track

        track('login', user=None)  # must not raise

    def test_login_updates_last_active(self):
        """The end-to-end path: logging in marks the user active."""
        response = self.client.post(
            reverse('login'),
            {'email': 'active@example.com', 'password': 'SuperSecret123!'},
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.user.refresh_from_db()
        self.assertIsNotNone(self.user.last_active_at)


class PasswordResetDomainTests(APITestCase):
    """
    Reset links and the reset form must live on the PWA domain (APP_URL).
    Served from the backend domain, iOS stores the suggested password under
    appadmin.houseofbeers.nl and the app can never autofill it — members got
    stuck in a reset loop (van Zeeland, 06-11-2026).
    """

    def setUp(self):
        self.user = User.objects.create_user(
            username='lotte@example.com',
            email='lotte@example.com',
            password='OldPassword123!',
        )

    def test_reset_email_links_to_app_domain(self):
        from django.core import mail
        from django.conf import settings

        response = self.client.post(
            reverse('password_reset'), {'email': 'lotte@example.com'}, format='json'
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(f"{settings.APP_URL}/reset-password?uid=", mail.outbox[0].body)

    def test_legacy_reset_page_redirects_to_app_domain(self):
        from django.conf import settings

        response = self.client.get(
            reverse('password_reset_page'), {'uid': 'abc', 'token': 'def-123'}
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response['Location'],
            f"{settings.APP_URL}/reset-password?uid=abc&token=def-123",
        )

    def test_confirm_returns_email_for_login_prefill(self):
        from django.contrib.auth.tokens import default_token_generator
        from django.utils.encoding import force_bytes
        from django.utils.http import urlsafe_base64_encode

        uid = urlsafe_base64_encode(force_bytes(self.user.pk))
        token = default_token_generator.make_token(self.user)

        response = self.client.post(
            reverse('password_reset_confirm'),
            {
                'uid': uid,
                'token': token,
                'password': 'NewPassword456!',
                'password_confirm': 'NewPassword456!',
            },
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['email'], 'lotte@example.com')
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('NewPassword456!'))


class EmailCaseInsensitivityTests(APITestCase):
    """
    Phone keyboards auto-capitalize the email field, which used to strand
    users: login and password reset matched case-sensitively. Emails are now
    stored lowercase and looked up case-insensitively — but exact matches win,
    because legacy case-duplicate account pairs exist and both must stay
    reachable.
    """

    def setUp(self):
        self.user = User.objects.create_user(
            username='ruud@example.com',
            email='ruud@example.com',
            password='SuperSecret123!',
        )

    def test_login_ignores_email_case(self):
        response = self.client.post(
            reverse('login'),
            {'email': 'Ruud@Example.com', 'password': 'SuperSecret123!'},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_password_reset_ignores_email_case(self):
        from django.core import mail

        response = self.client.post(
            reverse('password_reset'), {'email': 'Ruud@example.com'}, format='json'
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(mail.outbox), 1)

    def test_registration_stores_email_lowercase(self):
        with patch('users.views.ShopifyService') as mock_shopify:
            mock_shopify.return_value.link_customer_to_user.return_value = False
            response = self.client.post(
                reverse('register'),
                {
                    'email': 'New.User@Example.com',
                    'password': 'SuperSecret123!',
                    'password_confirm': 'SuperSecret123!',
                },
                format='json',
            )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        user = User.objects.get(email='new.user@example.com')
        self.assertEqual(user.username, 'new.user@example.com')

    def test_registration_rejects_case_variant_of_existing_email(self):
        """No new Foo@x.com / foo@x.com duplicate pairs."""
        response = self.client.post(
            reverse('register'),
            {
                'email': 'RUUD@example.com',
                'password': 'SuperSecret123!',
                'password_confirm': 'SuperSecret123!',
            },
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('email', response.data)
        self.assertEqual(User.objects.count(), 1)

    def test_exact_match_wins_over_case_insensitive(self):
        """Both halves of a legacy duplicate pair stay reachable."""
        twin = User.objects.create_user(
            username='Ruud@example.com',
            email='Ruud@example.com',
            password='OtherSecret123!',
        )

        self.assertEqual(
            User.objects.get_by_natural_key('Ruud@example.com').pk, twin.pk
        )
        self.assertEqual(
            User.objects.get_by_natural_key('ruud@example.com').pk, self.user.pk
        )

    def test_ambiguous_case_variant_of_duplicate_pair_does_not_crash(self):
        """A third casing matches neither exactly and two case-insensitively;
        it must raise DoesNotExist (auth failure), not MultipleObjectsReturned
        (a 500)."""
        User.objects.create_user(
            username='Ruud@example.com',
            email='Ruud@example.com',
            password='OtherSecret123!',
        )

        with self.assertRaises(User.DoesNotExist):
            User.objects.get_by_natural_key('RUUD@example.com')


class ShopifyEndsAtTests(APITestCase):
    """create_basic_discount accepts an optional expiry."""

    def _service(self):
        from users.services import ShopifyService
        return ShopifyService()

    def test_graphql_discount_ends_at_is_optional(self):
        service = self._service()
        ends_at = timezone.now() + timedelta(days=30)

        with patch.object(service, '_graphql_request', return_value=None) as mock_gql:
            service.create_basic_discount(
                code='X', title='t', discount_type='percentage', value=10
            )
            self.assertNotIn('endsAt', mock_gql.call_args.args[1]['basicCodeDiscount'])

            service.create_basic_discount(
                code='X', title='t', discount_type='percentage', value=10, ends_at=ends_at
            )
            self.assertEqual(
                mock_gql.call_args.args[1]['basicCodeDiscount']['endsAt'],
                ends_at.isoformat(),
            )


class ShopifyCombinesWithTests(APITestCase):
    """
    Every code we mint must be stackable with the other codes a member holds.

    Shopify defaults combinesWith to all-false, so omitting the field is the
    same as saying "this code stands alone" — which is what members were
    running into. These tests pin the field down at the payload level.
    """

    def _service(self):
        from users.services import ShopifyService
        return ShopifyService()

    def _basic_payload(self, mock_gql):
        return mock_gql.call_args.args[1]['basicCodeDiscount']

    def test_basic_discount_combines_with_everything_by_default(self):
        service = self._service()
        with patch.object(service, '_graphql_request', return_value=None) as mock_gql:
            service.create_basic_discount(
                code='HOB-X', title='t', discount_type='fixed_amount', value=5
            )

        self.assertEqual(
            self._basic_payload(mock_gql)['combinesWith'],
            {'orderDiscounts': True, 'productDiscounts': True, 'shippingDiscounts': True},
        )

    def test_free_product_discount_combines_with_everything(self):
        """Raffle prizes go through create_free_product_discount."""
        service = self._service()
        with patch.object(service, '_graphql_request', return_value=None) as mock_gql:
            service.create_free_product_discount(
                code='WIN-X', title='t', product_id='gid://shopify/Product/1'
            )

        self.assertEqual(
            self._basic_payload(mock_gql)['combinesWith'],
            {'orderDiscounts': True, 'productDiscounts': True, 'shippingDiscounts': True},
        )

    def test_free_shipping_discount_combines_with_everything(self):
        service = self._service()
        with patch.object(service, '_graphql_request', return_value=None) as mock_gql:
            service.create_free_shipping_discount(code='HOB-X', title='t')

        payload = mock_gql.call_args.args[1]['freeShippingCodeDiscount']
        self.assertEqual(
            payload['combinesWith'],
            {'orderDiscounts': True, 'productDiscounts': True, 'shippingDiscounts': True},
        )

    def test_combines_with_can_be_overridden(self):
        """An explicit {} mints a stand-alone code without touching the default."""
        service = self._service()
        with patch.object(service, '_graphql_request', return_value=None) as mock_gql:
            service.create_basic_discount(
                code='HOB-X', title='t', discount_type='percentage', value=10,
                combines_with={},
            )

        self.assertEqual(self._basic_payload(mock_gql)['combinesWith'], {})

    def test_customer_id_locks_the_code_to_one_customer(self):
        """The birthday gift relies on this; it used to be a REST prerequisite."""
        service = self._service()
        with patch.object(service, '_graphql_request', return_value=None) as mock_gql:
            service.create_basic_discount(
                code='BDAY-X', title='t', discount_type='fixed_amount', value=5,
                customer_id='123456',
            )

        self.assertEqual(
            self._basic_payload(mock_gql)['customerSelection'],
            {'customers': {'add': ['gid://shopify/Customer/123456']}},
        )

    def test_without_customer_id_the_code_is_open(self):
        service = self._service()
        with patch.object(service, '_graphql_request', return_value=None) as mock_gql:
            service.create_basic_discount(
                code='HOB-X', title='t', discount_type='fixed_amount', value=5
            )

        self.assertEqual(
            self._basic_payload(mock_gql)['customerSelection'], {'all': True}
        )


class ShopifySetCombinesWithTests(APITestCase):
    """Repairing codes that were already minted non-combinable."""

    def _service(self):
        from users.services import ShopifyService
        return ShopifyService()

    def _responses(self, typename, update_key, user_errors=None):
        """codeDiscountNodeByCode lookup, then the update mutation."""
        return [
            {'codeDiscountNodeByCode': {
                'id': 'gid://shopify/DiscountCodeNode/7',
                'codeDiscount': {'__typename': typename},
            }},
            {update_key: {'userErrors': user_errors or []}},
        ]

    def test_basic_code_is_updated_through_the_basic_mutation(self):
        service = self._service()
        with patch.object(service, '_graphql_request') as mock_gql:
            mock_gql.side_effect = self._responses(
                'DiscountCodeBasic', 'discountCodeBasicUpdate'
            )
            result = service.set_discount_combines_with('HOB-ABC12345')

        self.assertEqual(result, 'updated')
        mutation, variables = mock_gql.call_args.args
        self.assertIn('discountCodeBasicUpdate', mutation)
        self.assertIn('basicCodeDiscount', mutation)
        self.assertEqual(variables['id'], 'gid://shopify/DiscountCodeNode/7')
        self.assertEqual(
            variables['input']['combinesWith'],
            {'orderDiscounts': True, 'productDiscounts': True, 'shippingDiscounts': True},
        )

    def test_free_shipping_code_uses_its_own_mutation(self):
        """A DiscountCodeBasic input cannot update a free-shipping discount."""
        service = self._service()
        with patch.object(service, '_graphql_request') as mock_gql:
            mock_gql.side_effect = self._responses(
                'DiscountCodeFreeShipping', 'discountCodeFreeShippingUpdate'
            )
            result = service.set_discount_combines_with('HOB-SHIP1234')

        self.assertEqual(result, 'updated')
        mutation, _variables = mock_gql.call_args.args
        self.assertIn('discountCodeFreeShippingUpdate', mutation)
        self.assertIn('freeShippingCodeDiscount', mutation)

    def test_missing_code_reports_not_found_without_updating(self):
        """Deleted in the Shopify admin: nothing to repair, not a failure."""
        service = self._service()
        with patch.object(service, '_graphql_request') as mock_gql:
            mock_gql.return_value = {'codeDiscountNodeByCode': None}
            result = service.set_discount_combines_with('HOB-GONE0000')

        self.assertEqual(result, 'not_found')
        self.assertEqual(mock_gql.call_count, 1)

    def test_user_errors_report_failed(self):
        service = self._service()
        with patch.object(service, '_graphql_request') as mock_gql:
            mock_gql.side_effect = self._responses(
                'DiscountCodeBasic', 'discountCodeBasicUpdate',
                user_errors=[{'code': 'INVALID', 'message': 'nope'}],
            )
            result = service.set_discount_combines_with('HOB-ABC12345')

        self.assertEqual(result, 'failed')

    def test_shopify_silence_reports_failed(self):
        service = self._service()
        with patch.object(service, '_graphql_request', return_value=None):
            result = service.set_discount_combines_with('HOB-ABC12345')

        self.assertEqual(result, 'failed')


class FindCustomerByEmailTests(APITestCase):
    """
    find_customer_by_email must URL-encode the query and never trust the
    first search result blindly - Shopify's `email:` search is a fuzzy/token
    match, not an exact lookup.
    """

    def _service(self):
        from users.services import ShopifyService
        return ShopifyService()

    def test_exact_match_is_accepted(self):
        service = self._service()
        with patch.object(service, '_request', return_value={
            'customers': [{'id': 123, 'email': 'Jan@Example.com'}]
        }):
            customer = service.find_customer_by_email('jan@example.com')

        self.assertEqual(customer['id'], 123)
        self.assertFalse(service.email_lookup_failed)

    def test_fuzzy_hit_with_no_exact_match_is_rejected(self):
        """Shopify can return a similar-but-different email; must not be taken."""
        service = self._service()
        with patch.object(service, '_request', return_value={
            'customers': [{'id': 999, 'email': 'jan.smid@example.com'}]
        }):
            customer = service.find_customer_by_email('jan@example.com')

        self.assertIsNone(customer)
        self.assertFalse(service.email_lookup_failed)

    def test_exact_match_is_picked_out_of_several_fuzzy_results(self):
        service = self._service()
        with patch.object(service, '_request', return_value={
            'customers': [
                {'id': 1, 'email': 'jan.smid@example.com'},
                {'id': 2, 'email': 'jan@example.com'},
                {'id': 3, 'email': 'jansen@example.com'},
            ]
        }):
            customer = service.find_customer_by_email('jan@example.com')

        self.assertEqual(customer['id'], 2)

    def test_plus_tagged_email_is_url_encoded_in_the_query(self):
        """A `+` in the search query used to be sent raw, breaking the lookup."""
        service = self._service()
        with patch.object(service, '_request', return_value=None) as mock_request:
            service.find_customer_by_email('jan+newsletter@example.com')

        _method, endpoint = mock_request.call_args.args
        self.assertIn('jan%2Bnewsletter%40example.com', endpoint)
        self.assertNotIn('jan+newsletter@example.com', endpoint)

    def test_shopify_failure_sets_email_lookup_failed(self):
        """_request returning None (API/network failure) must be distinguishable
        from a successful search with zero results."""
        service = self._service()
        with patch.object(service, '_request', return_value=None):
            customer = service.find_customer_by_email('jan@example.com')

        self.assertIsNone(customer)
        self.assertTrue(service.email_lookup_failed)

    def test_no_customers_in_response_is_not_an_api_failure(self):
        service = self._service()
        with patch.object(service, '_request', return_value={'customers': []}):
            customer = service.find_customer_by_email('jan@example.com')

        self.assertIsNone(customer)
        self.assertFalse(service.email_lookup_failed)


class ShopifyThrottleRetryTests(APITestCase):
    """
    429 handling for the REST helpers (_request, _paginated_request),
    mirroring ThrottleRetryTests for _graphql_request in
    test_shopify_fulfillment.py. All Shopify traffic here is mocked at the
    requests.request boundary (both helpers funnel through the shared
    _send_with_retry, which always calls requests.request, even
    _paginated_request's GETs) - everything else in this file mocks
    _request/_paginated_request themselves one layer up.
    """

    def _service(self):
        from users.services import ShopifyService
        return ShopifyService()

    def _response(self, status_code=200, payload=None, headers=None):
        response = MagicMock()
        response.status_code = status_code
        response.headers = headers or {}
        if status_code >= 400:
            response.raise_for_status.side_effect = (
                requests.exceptions.HTTPError(response=response)
            )
            response.text = 'throttled'
        else:
            response.raise_for_status.return_value = None
            response.json.return_value = payload
        return response

    # --- _request -----------------------------------------------------

    @patch('users.services.shopify.time.sleep')
    @patch('users.services.shopify.requests.request')
    def test_request_429_then_success_is_retried(self, mock_request, mock_sleep):
        service = self._service()
        mock_request.side_effect = [
            self._response(429),
            self._response(200, {'customers': []}),
        ]
        result = service._request('GET', 'customers/search.json', retries=3)

        self.assertEqual(result, {'customers': []})
        self.assertEqual(mock_request.call_count, 2)
        mock_sleep.assert_called_once()

    @patch('users.services.shopify.time.sleep')
    @patch('users.services.shopify.requests.request')
    def test_request_honours_retry_after_header(self, mock_request, mock_sleep):
        service = self._service()
        mock_request.side_effect = [
            self._response(429, headers={'Retry-After': '7'}),
            self._response(200, {'ok': True}),
        ]
        service._request('GET', 'customers/search.json', retries=3)

        mock_sleep.assert_called_once_with(7.0)

    @patch('users.services.shopify.time.sleep')
    @patch('users.services.shopify.requests.request')
    def test_request_falls_back_to_growing_sleep_without_retry_after(
        self, mock_request, mock_sleep
    ):
        """No Retry-After header: fall back to the same 1.5 * attempt
        backoff _graphql_request uses."""
        service = self._service()
        mock_request.side_effect = [
            self._response(429),
            self._response(429),
            self._response(200, {'ok': True}),
        ]
        service._request('GET', 'customers/search.json', retries=3)

        mock_sleep.assert_any_call(1.5)
        mock_sleep.assert_any_call(3.0)

    @patch('users.services.shopify.time.sleep')
    @patch('users.services.shopify.requests.request')
    def test_request_budget_exhausted_returns_none(self, mock_request, mock_sleep):
        service = self._service()
        mock_request.side_effect = [
            self._response(429),
            self._response(429),
        ]
        result = service._request('GET', 'customers/search.json', retries=1)

        self.assertIsNone(result)
        self.assertEqual(mock_request.call_count, 2)

    @patch('users.services.shopify.time.sleep')
    @patch('users.services.shopify.requests.request')
    def test_request_default_is_retries_off(self, mock_request, mock_sleep):
        """No caller passes retries today; the default must not retry at
        all, so every existing caller's behaviour is unchanged."""
        service = self._service()
        mock_request.side_effect = [self._response(429)]
        result = service._request('GET', 'customers/search.json')

        self.assertIsNone(result)
        self.assertEqual(mock_request.call_count, 1)
        mock_sleep.assert_not_called()

    @patch('users.services.shopify.requests.request')
    def test_exhausted_retry_budget_surfaces_as_api_error(self, mock_request):
        """
        End-to-end with the default (retries=0) budget: a single 429 is
        already 'budget exhausted' and must still return None - never
        raise, never silently look like 'not found' - so
        link_customer_to_user keeps recording 'api_error', exactly as it
        does for any other _request failure.
        """
        user = User.objects.create_user(
            username='throttled', email='throttled@example.com', password='pw12345!'
        )
        service = self._service()
        mock_request.side_effect = [self._response(429)]

        linked = service.link_customer_to_user(user)

        self.assertFalse(linked)
        self.assertTrue(service.email_lookup_failed)
        user.refresh_from_db()
        self.assertEqual(user.shopify_link_last_error, 'api_error')

    # --- _paginated_request --------------------------------------------

    @patch('users.services.shopify.time.sleep')
    @patch('users.services.shopify.requests.request')
    def test_paginated_request_429_mid_pagination_is_retried_not_truncated(
        self, mock_request, mock_sleep
    ):
        """
        A 429 on a LATER page must be retried in place, not treated as
        'no more pages' - silently returning only page 1 here would read
        to a caller as "that's all the orders", exactly the dangerous
        failure mode this change exists to prevent.
        """
        service = self._service()
        page1 = self._response(
            200, {'orders': [{'id': 1}]},
            headers={'Link': '<https://x.test/orders.json?page=2>; rel="next"'},
        )
        throttled = self._response(429)
        page2 = self._response(200, {'orders': [{'id': 2}]})
        mock_request.side_effect = [page1, throttled, page2]

        result = service._paginated_request('orders.json?limit=250', retries=2)

        self.assertEqual([o['id'] for o in result], [1, 2])
        self.assertEqual(mock_request.call_count, 3)
        mock_sleep.assert_called_once()

    @patch('users.services.shopify.time.sleep')
    @patch('users.services.shopify.requests.request')
    def test_paginated_request_default_is_retries_off(self, mock_request, mock_sleep):
        """No existing caller passes retries; a 429 must still truncate
        exactly as before when the feature isn't opted into."""
        service = self._service()
        mock_request.side_effect = [self._response(429)]

        result = service._paginated_request('orders.json?limit=250')

        self.assertEqual(result, [])
        self.assertEqual(mock_request.call_count, 1)
        mock_sleep.assert_not_called()

    @patch('users.services.shopify.requests.request')
    def test_paginated_request_raise_on_error_still_reraises_non_429(
        self, mock_request
    ):
        """raise_on_error's contract (re-raise vs. return partial results)
        must survive the new retry wrapping unchanged for ordinary (non-429)
        failures."""
        service = self._service()
        mock_request.side_effect = [self._response(500)]

        with self.assertRaises(requests.exceptions.RequestException):
            service._paginated_request(
                'orders.json?limit=250', raise_on_error=True
            )

    # --- instance-level rest_retries default ---------------------------

    @patch('users.services.shopify.time.sleep')
    @patch('users.services.shopify.requests.request')
    def test_instance_rest_retries_is_used_when_call_passes_none(
        self, mock_request, mock_sleep
    ):
        """A service built with rest_retries=3 (the nightly sweep's
        constructor arg) must retry a 429 even though the call site itself
        passes no retries argument."""
        from users.services import ShopifyService
        service = ShopifyService(rest_retries=3)
        mock_request.side_effect = [
            self._response(429),
            self._response(200, {'customers': []}),
        ]

        result = service._request('GET', 'customers/search.json')

        self.assertEqual(result, {'customers': []})
        self.assertEqual(mock_request.call_count, 2)
        mock_sleep.assert_called_once()

    @patch('users.services.shopify.time.sleep')
    @patch('users.services.shopify.requests.request')
    def test_default_constructed_service_still_does_not_retry(
        self, mock_request, mock_sleep
    ):
        """Guards the decision that ShopifyService() (no rest_retries arg)
        keeps retries off — RegisterView/sync_all_users/resync_user all
        construct it this way and must see no behaviour change."""
        service = self._service()
        mock_request.side_effect = [self._response(429)]

        result = service._request('GET', 'customers/search.json')

        self.assertIsNone(result)
        self.assertEqual(mock_request.call_count, 1)
        mock_sleep.assert_not_called()

    @patch('users.services.shopify.time.sleep')
    @patch('users.services.shopify.requests.request')
    def test_explicit_retries_argument_wins_over_instance_default(
        self, mock_request, mock_sleep
    ):
        """An explicit retries=0 at the call site must override a service
        built with rest_retries=3 - the explicit argument always wins."""
        from users.services import ShopifyService
        service = ShopifyService(rest_retries=3)
        mock_request.side_effect = [self._response(429)]

        result = service._request('GET', 'customers/search.json', retries=0)

        self.assertIsNone(result)
        self.assertEqual(mock_request.call_count, 1)
        mock_sleep.assert_not_called()


class UnlinkedFromShopifyTests(APITestCase):
    """
    NULL and '' must both count as unlinked - sync_all_users used to filter
    on __isnull only and silently skip every '' row.
    """

    def test_null_and_empty_string_are_both_unlinked(self):
        null_user = User.objects.create_user(
            username='nulluser', email='null@example.com', password='pw12345!'
        )
        null_user.shopify_customer_id = None
        null_user.save(update_fields=['shopify_customer_id'])

        empty_user = User.objects.create_user(
            username='emptyuser', email='empty@example.com', password='pw12345!'
        )
        empty_user.shopify_customer_id = ''
        empty_user.save(update_fields=['shopify_customer_id'])

        linked_user = User.objects.create_user(
            username='linkeduser', email='linked@example.com', password='pw12345!',
            shopify_customer_id='555',
        )

        unlinked_ids = set(
            User.objects.unlinked_from_shopify().values_list('id', flat=True)
        )

        self.assertIn(null_user.id, unlinked_ids)
        self.assertIn(empty_user.id, unlinked_ids)
        self.assertNotIn(linked_user.id, unlinked_ids)


class LinkCustomerDuplicateGuardTests(APITestCase):
    """
    Two production Shopify customer ids are already each shared by two
    users; the guard must stop a third from forming, and must not create any
    new duplicate pair either.
    """

    def _service(self):
        from users.services import ShopifyService
        return ShopifyService()

    def test_refuses_to_link_a_customer_id_another_user_already_holds(self):
        holder = User.objects.create_user(
            username='holder', email='holder@example.com', password='pw12345!',
            shopify_customer_id='42',
        )
        challenger = User.objects.create_user(
            username='challenger', email='challenger@example.com', password='pw12345!'
        )

        service = self._service()
        with patch.object(
            service, 'find_customer_by_email',
            return_value={'id': 42, 'email': 'challenger@example.com'},
        ):
            linked = service.link_customer_to_user(challenger)

        self.assertFalse(linked)
        challenger.refresh_from_db()
        # Still unlinked (whatever it was before - NULL here) - the point is
        # it was never overwritten with the contested customer id.
        self.assertFalse(challenger.shopify_customer_id)
        self.assertEqual(
            challenger.shopify_link_last_error, f'duplicate:{holder.id}'
        )
        self.assertIsNotNone(challenger.shopify_link_attempted_at)

        # The holder's own link must be untouched.
        holder.refresh_from_db()
        self.assertEqual(holder.shopify_customer_id, '42')

    def test_linking_the_same_user_again_is_not_treated_as_a_duplicate(self):
        """Re-syncing a user already linked to that same customer must still work."""
        user = User.objects.create_user(
            username='resync', email='resync@example.com', password='pw12345!',
            shopify_customer_id='42',
        )

        service = self._service()
        with patch.object(
            service, 'find_customer_by_email',
            return_value={'id': 42, 'email': 'resync@example.com'},
        ):
            linked = service.link_customer_to_user(user)

        self.assertTrue(linked)
        user.refresh_from_db()
        self.assertEqual(user.shopify_link_last_error, '')


class LinkCustomerBookkeepingTests(APITestCase):
    """shopify_link_attempted_at / shopify_link_last_error on every outcome."""

    def _service(self):
        from users.services import ShopifyService
        return ShopifyService()

    def test_success_clears_the_error_and_stamps_attempted_at(self):
        user = User.objects.create_user(
            username='success', email='success@example.com', password='pw12345!'
        )
        service = self._service()
        with patch.object(
            service, 'find_customer_by_email',
            return_value={'id': 7, 'email': 'success@example.com'},
        ):
            linked = service.link_customer_to_user(user)

        self.assertTrue(linked)
        user.refresh_from_db()
        self.assertEqual(user.shopify_link_last_error, '')
        self.assertIsNotNone(user.shopify_link_attempted_at)
        self.assertIsNotNone(user.shopify_linked_at)

    def test_not_found_is_recorded(self):
        user = User.objects.create_user(
            username='notfound', email='notfound@example.com', password='pw12345!'
        )
        service = self._service()
        service.email_lookup_failed = False
        with patch.object(service, 'find_customer_by_email', return_value=None):
            linked = service.link_customer_to_user(user)

        self.assertFalse(linked)
        user.refresh_from_db()
        self.assertEqual(user.shopify_link_last_error, 'not_found')
        self.assertIsNotNone(user.shopify_link_attempted_at)

    def test_api_error_is_distinguished_from_not_found(self):
        """find_customer_by_email failing to reach Shopify is a different
        outcome than Shopify answering with no exact match."""
        user = User.objects.create_user(
            username='apierror', email='apierror@example.com', password='pw12345!'
        )
        service = self._service()

        def fake_lookup(email):
            service.email_lookup_failed = True
            return None

        with patch.object(service, 'find_customer_by_email', side_effect=fake_lookup):
            linked = service.link_customer_to_user(user)

        self.assertFalse(linked)
        user.refresh_from_db()
        self.assertEqual(user.shopify_link_last_error, 'api_error')


class RelinkUnlinkedUsersTaskTests(APITestCase):
    """The nightly sweep's summary counters."""

    def test_summary_counts_linked_not_found_and_errors(self):
        from users.tasks import relink_unlinked_users

        linked_target = User.objects.create_user(
            username='willlink', email='willlink@example.com', password='pw12345!'
        )
        User.objects.create_user(
            username='stays', email='stays@example.com', password='pw12345!'
        )
        errors_user = User.objects.create_user(
            username='breaks', email='breaks@example.com', password='pw12345!'
        )
        # Already linked: must not be touched by the sweep at all.
        User.objects.create_user(
            username='alreadylinked', email='alreadylinked@example.com',
            password='pw12345!', shopify_customer_id='900',
        )

        def fake_link(user, email=None):
            if user.id == linked_target.id:
                return True
            if user.id == errors_user.id:
                raise RuntimeError('Shopify down')
            return False

        with patch('users.services.ShopifyService') as mock_service_cls, \
             patch('users.tasks.time.sleep') as mock_sleep:
            mock_service_cls.return_value.link_customer_to_user.side_effect = fake_link
            stats = relink_unlinked_users()

        self.assertEqual(stats['attempted'], 3)
        self.assertEqual(stats['linked'], 1)
        self.assertEqual(stats['not_found'], 1)
        self.assertEqual(stats['errors'], 1)
        # Staggered: slept between attempts, not before the first one.
        self.assertEqual(mock_sleep.call_count, 2)

    def test_service_is_built_with_the_sweeps_retry_budget(self):
        """The sweep must opt into throttle retries via rest_retries - the
        whole point of adding it was to stop a 429 here degrading into
        api_error, unlike the synchronous paths that stay at the default."""
        from users.tasks import RELINK_REST_RETRIES, relink_unlinked_users

        with patch('users.services.ShopifyService') as mock_service_cls, \
             patch('users.tasks.time.sleep'):
            mock_service_cls.return_value.link_customer_to_user.return_value = False
            relink_unlinked_users()

        mock_service_cls.assert_called_once_with(rest_retries=RELINK_REST_RETRIES)


class AdminActionTests(APITestCase):
    """
    The admin test-send and force-gift actions.

    These exist so the notification and birthday flows can be verified on a
    live site without waiting for a real birthday, so they need to work.
    """

    def setUp(self):
        from django.contrib.admin.sites import AdminSite
        from users.admin import UserAdmin

        self.admin = UserAdmin(User, AdminSite())
        self.user = User.objects.create_user(
            username='giftee', email='giftee@example.com', password='pw12345!',
            birthdate=date(1990, 6, 15),
        )
        self.user.birthdate_set_at = timezone.now() - timedelta(days=400)
        self.user.save(update_fields=['birthdate_set_at'])

        self.request = type('R', (), {})()
        self.messages = []
        self.admin.message_user = lambda req, msg, level=None: self.messages.append(msg)

    def test_send_test_notification_uses_the_real_pipeline(self):
        """It must go through send_notification, not push directly, so the
        result reflects what production would actually do."""
        self.admin.send_test_notification(
            self.request, User.objects.filter(pk=self.user.pk)
        )
        from notifications.models import NotificationDelivery
        delivery = NotificationDelivery.objects.get(user=self.user)
        self.assertEqual(delivery.kind, 'transactional')
        # No push subscription exists so push is skipped, and email is off by
        # default (users only get email after explicitly opting in).
        self.assertEqual(delivery.push_status, 'skipped')
        self.assertEqual(delivery.email_status, 'skipped')
        self.assertIn('push=skipped', self.messages[0])

    def test_test_notification_can_be_sent_repeatedly(self):
        """A timestamped dedupe key means the action is not one-shot.

        Note the timestamp has second granularity, so two clicks inside the
        same second deliberately collapse into one send — which is a useful
        guard against a double-click, not a defect.
        """
        from notifications.models import NotificationDelivery
        qs = User.objects.filter(pk=self.user.pk)

        self.admin.send_test_notification(self.request, qs)
        first = NotificationDelivery.objects.get(user=self.user)
        self.assertTrue(first.dedupe_key.startswith(f'admin-test:{self.user.id}:'))

        # Re-run with the clock moved on, as a later click would.
        with patch('users.admin.timezone') as mock_tz:
            mock_tz.now.return_value.strftime.return_value = '29991231235959'
            self.admin.send_test_notification(self.request, qs)

        self.assertEqual(
            NotificationDelivery.objects.filter(user=self.user).count(), 2
        )

    @patch('loyalty.tasks._issue_birthday_gift', return_value=True)
    def test_force_gift_issues_on_any_day(self, mock_issue):
        """The whole point: no waiting for the birthday or the send hour."""
        self.admin.issue_birthday_gift_now(
            self.request, User.objects.filter(pk=self.user.pk)
        )
        mock_issue.assert_called_once()
        self.assertIn('Issued 1', self.messages[0])

    @patch('loyalty.tasks._issue_birthday_gift', return_value=True)
    def test_force_gift_still_honours_one_per_year(self, mock_issue):
        """Forcing must not become a way to hand out unlimited gifts."""
        from loyalty.models import BirthdayReward
        BirthdayReward.objects.create(
            user=self.user, year=timezone.localtime().year,
            discount_code='EXISTING', expires_at=timezone.now() + timedelta(days=30),
        )
        self.admin.issue_birthday_gift_now(
            self.request, User.objects.filter(pk=self.user.pk)
        )
        mock_issue.assert_not_called()
        self.assertIn('already received one', ' '.join(self.messages))

    @patch('loyalty.tasks._issue_birthday_gift', return_value=True)
    def test_force_gift_skips_users_without_a_birthdate(self, mock_issue):
        other = User.objects.create_user(
            username='nobday', email='nobday@example.com', password='pw12345!')
        self.admin.issue_birthday_gift_now(
            self.request, User.objects.filter(pk=other.pk)
        )
        mock_issue.assert_not_called()
        self.assertIn('no birthdate set', ' '.join(self.messages))

    @patch('loyalty.tasks._issue_birthday_gift', side_effect=RuntimeError('Shopify down'))
    def test_force_gift_reports_failure_without_raising(self, mock_issue):
        """A Shopify outage must surface in the admin, not 500 the page."""
        self.admin.issue_birthday_gift_now(
            self.request, User.objects.filter(pk=self.user.pk)
        )
        self.assertIn('Shopify down', ' '.join(self.messages))

    @patch('users.services.ShopifyService')
    def test_relink_shopify_action_reports_the_three_outcomes(self, mock_service_cls):
        linked_user = self.user  # already has a birthdate, otherwise irrelevant here
        not_found_user = User.objects.create_user(
            username='notfound2', email='notfound2@example.com', password='pw12345!'
        )
        error_user = User.objects.create_user(
            username='error2', email='error2@example.com', password='pw12345!'
        )

        def fake_link(user, email=None):
            if user.id == linked_user.id:
                return True
            if user.id == error_user.id:
                raise RuntimeError('Shopify down')
            user.shopify_link_last_error = 'not_found'
            return False

        mock_service_cls.return_value.link_customer_to_user.side_effect = fake_link

        self.admin.relink_shopify(
            self.request,
            User.objects.filter(pk__in=[linked_user.pk, not_found_user.pk, error_user.pk]),
        )

        self.assertIn('1 gekoppeld, 1 niet gevonden, 1 fouten.', self.messages)


class NormalizePhoneTests(APITestCase):
    """users/phone.py — the second Shopify join key's normalization."""

    def test_plus32_number_normalizes_correctly(self):
        """Belgian numbers must parse correctly even with NL as the default
        region fallback — the explicit country code wins."""
        from users.phone import normalize_phone

        result = normalize_phone('+32470123456')

        self.assertEqual(result['e164'], '+32470123456')
        self.assertTrue(result['is_valid'])
        self.assertIn('+32470123456', result['search_variants'])

    def test_unparseable_number_returns_empty_without_raising(self):
        from users.phone import normalize_phone

        result = normalize_phone('not-a-phone-number')

        self.assertEqual(result['e164'], '')
        self.assertFalse(result['is_valid'])
        self.assertEqual(result['search_variants'], [])

    def test_empty_input_returns_empty_without_raising(self):
        from users.phone import normalize_phone

        self.assertEqual(normalize_phone('')['e164'], '')
        self.assertEqual(normalize_phone(None)['e164'], '')


class PhoneRegistrationTests(APITestCase):
    """POST /api/auth/register/ with an optional phone field."""

    def setUp(self):
        self.url = reverse('register')
        patcher = patch('users.views.ShopifyService')
        self.mock_shopify = patcher.start()
        self.addCleanup(patcher.stop)
        self.mock_shopify.return_value.link_customer_to_user.return_value = False

    def _payload(self, **overrides):
        payload = {
            'email': 'phoneuser@example.com',
            'password': 'SuperSecret123!',
            'password_confirm': 'SuperSecret123!',
            'first_name': 'Phone',
            'last_name': 'User',
        }
        payload.update(overrides)
        return payload

    def test_registration_without_phone_still_works(self):
        """Optional: existing/other clients that never send one keep working."""
        response = self.client.post(self.url, self._payload(), format='json')

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        user = User.objects.get(email='phoneuser@example.com')
        self.assertEqual(user.phone, '')
        self.assertEqual(user.phone_e164, '')

    def test_valid_phone_is_stored_and_normalized(self):
        response = self.client.post(
            self.url, self._payload(phone='+31612345678'), format='json'
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        user = User.objects.get(email='phoneuser@example.com')
        self.assertEqual(user.phone, '+31612345678')
        self.assertEqual(user.phone_e164, '+31612345678')

    def test_unparseable_phone_at_registration_never_blocks_the_account(self):
        """The whole point: a bad phone must store the raw value and leave
        phone_e164 empty, never fail registration."""
        response = self.client.post(
            self.url, self._payload(phone='not-a-phone-number'), format='json'
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        user = User.objects.get(email='phoneuser@example.com')
        self.assertEqual(user.phone, 'not-a-phone-number')
        self.assertEqual(user.phone_e164, '')


class UserSerializerPhoneTests(APITestCase):
    """phone exposure on /api/users/me/ — display only (see serializer note)."""

    def setUp(self):
        self.user = User.objects.create_user(
            username='phoneme@example.com', email='phoneme@example.com',
            password='SuperSecret123!', phone='+31612345678', phone_e164='+31612345678',
        )
        self.client.force_authenticate(user=self.user)
        self.url = reverse('user_me')

    def test_me_exposes_phone(self):
        response = self.client.get(self.url)
        self.assertEqual(response.data['phone'], '+31612345678')

    def test_me_patch_cannot_change_phone(self):
        """No endpoint re-normalizes phone_e164 on edit yet, so it is
        read-only on this serializer, like birthdate."""
        response = self.client.patch(self.url, {'phone': '+31600000000'}, format='json')

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.user.refresh_from_db()
        self.assertEqual(self.user.phone, '+31612345678')


class FindCustomerByPhoneTests(APITestCase):
    """
    find_customer_by_phone must search every normalised variant and never
    trust the first hit blindly - Shopify's `phone:` search is fuzzy/token,
    exactly like `email:` on find_customer_by_email.
    """

    def _service(self):
        from users.services import ShopifyService
        return ShopifyService()

    def test_exact_match_is_accepted(self):
        service = self._service()
        with patch.object(service, '_request', return_value={
            'customers': [{'id': 123, 'email': '', 'phone': '+31612345678'}]
        }):
            customer = service.find_customer_by_phone('+31612345678')

        self.assertEqual(customer['id'], 123)
        self.assertFalse(service.phone_lookup_failed)

    def test_fuzzy_hit_with_no_exact_match_is_rejected(self):
        service = self._service()
        with patch.object(service, '_request', return_value={
            'customers': [{'id': 999, 'email': '', 'phone': '+31699999999'}]
        }):
            customer = service.find_customer_by_phone('+31612345678')

        self.assertIsNone(customer)
        self.assertFalse(service.phone_lookup_failed)

    def test_empty_phone_returns_none_without_a_request(self):
        service = self._service()
        with patch.object(service, '_request') as mock_request:
            customer = service.find_customer_by_phone('')

        self.assertIsNone(customer)
        mock_request.assert_not_called()

    def test_shopify_failure_sets_phone_lookup_failed(self):
        service = self._service()
        with patch.object(service, '_request', return_value=None):
            customer = service.find_customer_by_phone('+31612345678')

        self.assertIsNone(customer)
        self.assertTrue(service.phone_lookup_failed)

    def test_no_customers_in_response_is_not_an_api_failure(self):
        service = self._service()
        with patch.object(service, '_request', return_value={'customers': []}):
            customer = service.find_customer_by_phone('+31612345678')

        self.assertIsNone(customer)
        self.assertFalse(service.phone_lookup_failed)


class LinkCustomerByPhoneTests(APITestCase):
    """
    The phone fallback join key: tried only when email finds nothing, and
    only auto-linked when there's no email collision on the matched
    customer. Covers the three documented outcomes.
    """

    def _service(self):
        from users.services import ShopifyService
        return ShopifyService()

    def test_phone_match_on_customer_with_no_email_links(self):
        user = User.objects.create_user(
            username='nophoneemail', email='nophoneemail@example.com',
            password='pw12345!', phone='+31612345678', phone_e164='+31612345678',
        )
        service = self._service()
        # This test is about the phone-match mechanics, not the email
        # backfill - backfill_customer_email is the one new call this
        # empty-email match would otherwise trigger for real, so it is
        # mocked here (see EmailBackfillTests for that behaviour itself).
        with patch.object(service, 'find_customer_by_email', return_value=None), \
             patch.object(
                 service, 'find_customer_by_phone',
                 return_value={'id': 501, 'email': ''},
             ), \
             patch.object(service, 'backfill_customer_email') as mock_backfill:
            linked = service.link_customer_to_user(user)

        self.assertTrue(linked)
        user.refresh_from_db()
        self.assertEqual(user.shopify_customer_id, '501')
        self.assertEqual(user.shopify_link_last_error, '')
        self.assertIsNotNone(user.shopify_linked_at)
        mock_backfill.assert_called_once_with('501', user.email)

    def test_phone_match_on_customer_with_matching_email_links(self):
        """Same email, different casing — must still be treated as no conflict."""
        user = User.objects.create_user(
            username='samephoneemail', email='Same@Example.com',
            password='pw12345!', phone='+31612345678', phone_e164='+31612345678',
        )
        service = self._service()
        with patch.object(service, 'find_customer_by_email', return_value=None), \
             patch.object(
                 service, 'find_customer_by_phone',
                 return_value={'id': 502, 'email': 'same@example.com'},
             ):
            linked = service.link_customer_to_user(user)

        self.assertTrue(linked)
        user.refresh_from_db()
        self.assertEqual(user.shopify_customer_id, '502')

    def test_phone_match_with_different_email_does_not_link(self):
        user = User.objects.create_user(
            username='conflictphone', email='conflictphone@example.com',
            password='pw12345!', phone='+31612345678', phone_e164='+31612345678',
        )
        service = self._service()
        with patch.object(service, 'find_customer_by_email', return_value=None), \
             patch.object(
                 service, 'find_customer_by_phone',
                 return_value={'id': 503, 'email': 'someoneelse@example.com'},
             ):
            linked = service.link_customer_to_user(user)

        self.assertFalse(linked)
        user.refresh_from_db()
        self.assertEqual(user.shopify_link_last_error, 'phone_conflict:503')
        self.assertFalse(user.shopify_customer_id)

    def test_duplicate_guard_wins_over_a_phone_match(self):
        """Another user already holding that customer id must block the
        phone path exactly as it blocks the email path, even when the
        matched customer's email would otherwise have been a conflict."""
        holder = User.objects.create_user(
            username='phoneholder', email='phoneholder@example.com',
            password='pw12345!', shopify_customer_id='504',
        )
        challenger = User.objects.create_user(
            username='phonechallenger', email='phonechallenger@example.com',
            password='pw12345!', phone='+31612345678', phone_e164='+31612345678',
        )
        service = self._service()
        with patch.object(service, 'find_customer_by_email', return_value=None), \
             patch.object(
                 service, 'find_customer_by_phone',
                 return_value={'id': 504, 'email': 'unrelated@example.com'},
             ):
            linked = service.link_customer_to_user(challenger)

        self.assertFalse(linked)
        challenger.refresh_from_db()
        self.assertEqual(
            challenger.shopify_link_last_error, f'duplicate:{holder.id}'
        )
        self.assertFalse(challenger.shopify_customer_id)
        holder.refresh_from_db()
        self.assertEqual(holder.shopify_customer_id, '504')

    def test_phone_is_not_tried_when_email_already_matched(self):
        user = User.objects.create_user(
            username='emailwins', email='emailwins@example.com',
            password='pw12345!', phone='+31612345678', phone_e164='+31612345678',
        )
        service = self._service()
        with patch.object(
                 service, 'find_customer_by_email',
                 return_value={'id': 505, 'email': 'emailwins@example.com'},
             ), \
             patch.object(service, 'find_customer_by_phone') as mock_phone:
            linked = service.link_customer_to_user(user)

        self.assertTrue(linked)
        mock_phone.assert_not_called()

    def test_phone_is_not_tried_without_a_phone_e164(self):
        """No phone on file: must stay a plain not_found, no phone search."""
        user = User.objects.create_user(
            username='nophoneatall', email='nophoneatall@example.com',
            password='pw12345!',
        )
        service = self._service()
        with patch.object(service, 'find_customer_by_email', return_value=None), \
             patch.object(service, 'find_customer_by_phone') as mock_phone:
            linked = service.link_customer_to_user(user)

        self.assertFalse(linked)
        mock_phone.assert_not_called()
        user.refresh_from_db()
        self.assertEqual(user.shopify_link_last_error, 'not_found')

    def test_api_error_from_phone_lookup_is_reported_as_api_error(self):
        user = User.objects.create_user(
            username='phoneapierror', email='phoneapierror@example.com',
            password='pw12345!', phone='+31612345678', phone_e164='+31612345678',
        )
        service = self._service()

        def fake_phone_lookup(phone_e164):
            service.phone_lookup_failed = True
            return None

        with patch.object(service, 'find_customer_by_email', return_value=None), \
             patch.object(service, 'find_customer_by_phone', side_effect=fake_phone_lookup):
            linked = service.link_customer_to_user(user)

        self.assertFalse(linked)
        user.refresh_from_db()
        self.assertEqual(user.shopify_link_last_error, 'api_error')


class BackfillCustomerEmailTests(APITestCase):
    """
    ShopifyService.backfill_customer_email — the raw customerUpdate call.
    Closes the gap where a WhatsApp-only Shopify customer has a phone but
    no email, so Shopify refuses to complete a draft-order invoice
    checkout against them.
    """

    def _service(self):
        from users.services import ShopifyService
        return ShopifyService()

    def test_success_returns_updated(self):
        service = self._service()
        with patch.object(service, '_graphql_request') as mock_gql:
            mock_gql.return_value = {
                'customerUpdate': {
                    'customer': {
                        'id': 'gid://shopify/Customer/801', 'email': 'a@b.com',
                    },
                    'userErrors': [],
                }
            }
            result = service.backfill_customer_email('801', 'a@b.com')

        self.assertEqual(result, 'updated')
        mutation, variables = mock_gql.call_args.args
        self.assertIn('customerUpdate', mutation)
        self.assertNotIn('customerMerge', mutation)
        self.assertEqual(variables['input']['id'], 'gid://shopify/Customer/801')
        self.assertEqual(variables['input']['email'], 'a@b.com')

    def test_taken_user_error_returns_email_taken(self):
        """Not a failure to retry — a human has to resolve two customers
        claiming one email, and never via customerMerge."""
        service = self._service()
        with patch.object(service, '_graphql_request') as mock_gql:
            mock_gql.return_value = {
                'customerUpdate': {
                    'customer': None,
                    'userErrors': [{
                        'field': ['email'],
                        'message': 'Email has already been taken',
                    }],
                }
            }
            result = service.backfill_customer_email('802', 'taken@example.com')

        self.assertEqual(result, 'email_taken')

    def test_other_user_error_returns_failed(self):
        service = self._service()
        with patch.object(service, '_graphql_request') as mock_gql:
            mock_gql.return_value = {
                'customerUpdate': {
                    'customer': None,
                    'userErrors': [{'field': ['email'], 'message': 'is invalid'}],
                }
            }
            result = service.backfill_customer_email('803', 'not-an-email')

        self.assertEqual(result, 'failed')

    def test_taken_error_on_a_different_field_is_not_email_taken(self):
        """"...already been taken" also fires for an address field, not
        just email - the field path must narrow it, or an unrelated
        conflict would get misreported as the email being taken."""
        service = self._service()
        with patch.object(service, '_graphql_request') as mock_gql:
            mock_gql.return_value = {
                'customerUpdate': {
                    'customer': None,
                    'userErrors': [{
                        'field': ['defaultAddress', 'address1'],
                        'message': 'Address has already been taken',
                    }],
                }
            }
            result = service.backfill_customer_email('805', 'a@b.com')

        self.assertEqual(result, 'failed')

    def test_taken_error_with_no_field_falls_back_to_the_message(self):
        """When Shopify reports no field at all there is nothing to
        narrow with, so the message text alone decides."""
        service = self._service()
        with patch.object(service, '_graphql_request') as mock_gql:
            mock_gql.return_value = {
                'customerUpdate': {
                    'customer': None,
                    'userErrors': [{
                        'field': None,
                        'message': 'Email has already been taken',
                    }],
                }
            }
            result = service.backfill_customer_email('806', 'a@b.com')

        self.assertEqual(result, 'email_taken')

    def test_shopify_silence_returns_failed(self):
        service = self._service()
        with patch.object(service, '_graphql_request', return_value=None):
            result = service.backfill_customer_email('804', 'a@b.com')

        self.assertEqual(result, 'failed')


class SyncCustomerEmailTests(APITestCase):
    """ShopifyService.sync_customer_email — the write-only-into-empty guard
    that decides whether backfill_customer_email is even safe to call."""

    def _service(self):
        from users.services import ShopifyService
        return ShopifyService()

    def _user(self):
        return User.objects.create_user(
            username='syncemail', email='syncemail@example.com', password='pw12345!',
        )

    def test_known_empty_email_triggers_a_write(self):
        """current_email passed in (the _complete_link path): no extra
        Shopify call needed to know it's empty."""
        service = self._service()
        user = self._user()
        with patch.object(
                 service, 'backfill_customer_email', return_value='updated'
             ) as mock_backfill, \
             patch.object(service, 'get_customer') as mock_get:
            service.sync_customer_email(user, '901', user.email, current_email='')

        mock_get.assert_not_called()
        mock_backfill.assert_called_once_with('901', user.email)

    def test_known_non_empty_email_skips_the_write(self):
        service = self._service()
        user = self._user()
        with patch.object(service, 'backfill_customer_email') as mock_backfill:
            service.sync_customer_email(
                user, '902', user.email, current_email='existing@example.com'
            )

        mock_backfill.assert_not_called()

    def test_unknown_email_is_fetched_before_deciding(self):
        """current_email omitted (the already-linked-member path, e.g. a
        profile email change): must fetch the live value rather than
        guess whether it's safe to write."""
        service = self._service()
        user = self._user()
        with patch.object(
                 service, 'get_customer', return_value={'email': ''}
             ) as mock_get, \
             patch.object(
                 service, 'backfill_customer_email', return_value='updated'
             ) as mock_backfill:
            service.sync_customer_email(user, '903', user.email)

        mock_get.assert_called_once_with('903')
        mock_backfill.assert_called_once_with('903', user.email)

    def test_fetch_failure_skips_the_write_without_raising(self):
        service = self._service()
        user = self._user()
        with patch.object(service, 'get_customer', return_value=None), \
             patch.object(service, 'backfill_customer_email') as mock_backfill:
            service.sync_customer_email(user, '904', user.email)

        mock_backfill.assert_not_called()

    def test_fetched_non_empty_email_skips_the_write(self):
        service = self._service()
        user = self._user()
        with patch.object(
                 service, 'get_customer',
                 return_value={'email': 'already@example.com'},
             ), \
             patch.object(service, 'backfill_customer_email') as mock_backfill:
            service.sync_customer_email(user, '9035', user.email)

        mock_backfill.assert_not_called()

    def test_empty_new_email_is_a_no_op(self):
        service = self._service()
        user = self._user()
        with patch.object(service, 'get_customer') as mock_get, \
             patch.object(service, 'backfill_customer_email') as mock_backfill:
            service.sync_customer_email(user, '905', '')

        mock_get.assert_not_called()
        mock_backfill.assert_not_called()

    def test_email_taken_records_the_marker(self):
        service = self._service()
        user = self._user()
        with patch.object(
            service, 'backfill_customer_email', return_value='email_taken'
        ):
            service.sync_customer_email(user, '906', user.email, current_email='')

        user.refresh_from_db()
        self.assertEqual(user.shopify_link_last_error, 'email_taken:906')

    def test_successful_write_does_not_touch_the_error_field(self):
        service = self._service()
        user = self._user()
        with patch.object(
            service, 'backfill_customer_email', return_value='updated'
        ):
            service.sync_customer_email(user, '907', user.email, current_email='')

        user.refresh_from_db()
        self.assertEqual(user.shopify_link_last_error, '')


class CompleteLinkEmailBackfillTests(APITestCase):
    """
    The actual gap this closes: a WhatsApp-only Shopify customer has a
    phone but no email, so Shopify refuses to complete a draft-order
    invoice checkout against them. The moment link_customer_to_user links
    such a customer, _complete_link must backfill the member's email onto
    it — write-only-into-empty, never via customerMerge, and never allowed
    to break the link itself.
    """

    def _service(self):
        from users.services import ShopifyService
        return ShopifyService()

    def test_links_a_phone_only_customer_and_writes_the_email(self):
        user = User.objects.create_user(
            username='phoneonly', email='phoneonly@example.com',
            password='pw12345!', phone='+31612345678', phone_e164='+31612345678',
        )
        service = self._service()
        with patch.object(service, 'find_customer_by_email', return_value=None), \
             patch.object(
                 service, 'find_customer_by_phone',
                 return_value={'id': 701, 'email': ''},
             ), \
             patch.object(service, '_graphql_request') as mock_gql:
            mock_gql.return_value = {
                'customerUpdate': {
                    'customer': {
                        'id': 'gid://shopify/Customer/701', 'email': user.email,
                    },
                    'userErrors': [],
                }
            }
            linked = service.link_customer_to_user(user)

        self.assertTrue(linked)
        user.refresh_from_db()
        self.assertEqual(user.shopify_customer_id, '701')
        mutation, variables = mock_gql.call_args.args
        self.assertIn('customerUpdate', mutation)
        self.assertNotIn('customerMerge', mutation)
        self.assertEqual(variables['input']['id'], 'gid://shopify/Customer/701')
        self.assertEqual(variables['input']['email'], user.email)

    def test_matched_customer_with_an_email_is_never_written_to(self):
        user = User.objects.create_user(
            username='hasemail', email='hasemail@example.com', password='pw12345!',
        )
        service = self._service()
        with patch.object(
                 service, 'find_customer_by_email',
                 return_value={'id': 702, 'email': 'hasemail@example.com'},
             ), \
             patch.object(service, 'backfill_customer_email') as mock_backfill:
            linked = service.link_customer_to_user(user)

        self.assertTrue(linked)
        mock_backfill.assert_not_called()

    def test_email_already_taken_records_marker_without_failing_the_link(self):
        user = User.objects.create_user(
            username='taken', email='taken@example.com', password='pw12345!',
            phone='+31612345678', phone_e164='+31612345678',
        )
        service = self._service()
        with patch.object(service, 'find_customer_by_email', return_value=None), \
             patch.object(
                 service, 'find_customer_by_phone',
                 return_value={'id': 703, 'email': ''},
             ), \
             patch.object(service, '_graphql_request') as mock_gql:
            mock_gql.return_value = {
                'customerUpdate': {
                    'customer': None,
                    'userErrors': [{
                        'field': ['email'],
                        'message': 'Email has already been taken',
                    }],
                }
            }
            linked = service.link_customer_to_user(user)

        self.assertTrue(linked)
        user.refresh_from_db()
        self.assertEqual(user.shopify_customer_id, '703')
        self.assertEqual(user.shopify_link_last_error, 'email_taken:703')
        # The taken case is a human decision — never resolved by merging.
        for call in mock_gql.call_args_list:
            self.assertNotIn('customerMerge', call.args[0])

    def test_email_backfill_failure_does_not_break_the_link(self):
        user = User.objects.create_user(
            username='backfillfails', email='backfillfails@example.com',
            password='pw12345!', phone='+31612345678', phone_e164='+31612345678',
        )
        service = self._service()
        with patch.object(service, 'find_customer_by_email', return_value=None), \
             patch.object(
                 service, 'find_customer_by_phone',
                 return_value={'id': 704, 'email': ''},
             ), \
             patch.object(
                 service, 'sync_customer_email',
                 side_effect=RuntimeError('Shopify down'),
             ):
            linked = service.link_customer_to_user(user)

        self.assertTrue(linked)
        user.refresh_from_db()
        self.assertEqual(user.shopify_customer_id, '704')


class UserMeEmailSyncTests(APITestCase):
    """
    PATCH /api/users/me/ email side effects (UserMeView._sync_shopify_email):
    link an unlinked member, or backfill the email onto an already-linked
    member's Shopify customer. Covers the case a member links by phone
    first (no email on the Shopify side) and only supplies their email
    later through the general profile screen rather than registration,
    the sync button, or the phone endpoint.
    """

    def setUp(self):
        self.url = reverse('user_me')
        patcher = patch('users.views.ShopifyService')
        self.mock_shopify_cls = patcher.start()
        self.addCleanup(patcher.stop)
        self.mock_service = self.mock_shopify_cls.return_value

    def test_unlinked_member_adding_an_email_attempts_a_link(self):
        user = User.objects.create_user(
            username='nolink@example.com', email='nolink@example.com',
            password='pw12345!',
        )
        self.client.force_authenticate(user=user)
        self.mock_service.link_customer_to_user.return_value = True

        response = self.client.patch(
            self.url, {'email': 'newnolink@example.com'}, format='json'
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.mock_service.link_customer_to_user.assert_called_once_with(user)
        self.mock_service.sync_customer_email.assert_not_called()

    def test_already_linked_member_changing_email_writes_back_not_relinks(self):
        user = User.objects.create_user(
            username='linked@example.com', email='linked@example.com',
            password='pw12345!', shopify_customer_id='950',
        )
        self.client.force_authenticate(user=user)

        response = self.client.patch(
            self.url, {'email': 'newlinked@example.com'}, format='json'
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        # The link stands - changing the email must NEVER re-run
        # link_customer_to_user, which could match a different Shopify
        # customer and silently repoint shopify_customer_id.
        self.mock_service.link_customer_to_user.assert_not_called()
        self.mock_service.sync_customer_email.assert_called_once_with(
            user, '950', 'newlinked@example.com'
        )
        user.refresh_from_db()
        self.assertEqual(user.shopify_customer_id, '950')

    def test_unchanged_email_makes_no_shopify_call(self):
        user = User.objects.create_user(
            username='same@example.com', email='same@example.com',
            password='pw12345!', shopify_customer_id='951',
        )
        self.client.force_authenticate(user=user)

        response = self.client.patch(
            self.url, {'email': 'same@example.com', 'first_name': 'Jan'},
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.mock_shopify_cls.assert_not_called()

    def test_patch_without_email_makes_no_shopify_call(self):
        user = User.objects.create_user(
            username='noemailfield@example.com', email='noemailfield@example.com',
            password='pw12345!', shopify_customer_id='952',
        )
        self.client.force_authenticate(user=user)

        response = self.client.patch(
            self.url, {'first_name': 'Jan'}, format='json'
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.mock_shopify_cls.assert_not_called()


class ShopifyLinkFilterTests(APITestCase):
    """The admin queue filter's four buckets."""

    def setUp(self):
        self.linked = User.objects.create_user(
            username='filterlinked', email='filterlinked@example.com',
            password='pw12345!', shopify_customer_id='1',
        )
        self.never_tried = User.objects.create_user(
            username='filternevertried', email='filternevertried@example.com',
            password='pw12345!',
        )
        self.has_error = User.objects.create_user(
            username='filtererror', email='filtererror@example.com',
            password='pw12345!',
        )
        self.has_error.shopify_link_last_error = 'not_found'
        self.has_error.save(update_fields=['shopify_link_last_error'])

    def _filtered(self, value):
        from users.admin import ShopifyLinkFilter

        f = ShopifyLinkFilter.__new__(ShopifyLinkFilter)
        f.used_parameters = {ShopifyLinkFilter.parameter_name: value} if value else {}
        return set(f.queryset(None, User.objects.all()).values_list('id', flat=True))

    def test_linked_bucket(self):
        ids = self._filtered('linked')
        self.assertIn(self.linked.id, ids)
        self.assertNotIn(self.never_tried.id, ids)
        self.assertNotIn(self.has_error.id, ids)

    def test_unlinked_bucket_excludes_recorded_errors(self):
        ids = self._filtered('unlinked')
        self.assertIn(self.never_tried.id, ids)
        self.assertNotIn(self.linked.id, ids)
        self.assertNotIn(self.has_error.id, ids)

    def test_error_bucket_is_unlinked_with_a_recorded_error(self):
        ids = self._filtered('error')
        self.assertIn(self.has_error.id, ids)
        self.assertNotIn(self.never_tried.id, ids)
        self.assertNotIn(self.linked.id, ids)

    def test_phone_conflict_lands_in_the_error_bucket(self):
        """phone_conflict:<id> is a non-empty shopify_link_last_error on an
        otherwise-unlinked row, so it must fall under 'Fout' like
        not_found/api_error/duplicate do."""
        phone_conflict_user = User.objects.create_user(
            username='filterphoneconflict', email='filterphoneconflict@example.com',
            password='pw12345!',
        )
        phone_conflict_user.shopify_link_last_error = 'phone_conflict:999'
        phone_conflict_user.save(update_fields=['shopify_link_last_error'])

        ids = self._filtered('error')
        self.assertIn(phone_conflict_user.id, ids)

    def test_email_taken_bucket_is_linked_with_the_marker(self):
        """email_taken:<id> is only ever written onto an already-LINKED
        user, so this bucket must be drawn from the linked side, not the
        error side - and must exclude an unlinked user carrying a
        different error, and a linked user with no error at all."""
        email_taken_user = User.objects.create_user(
            username='filteremailtaken', email='filteremailtaken@example.com',
            password='pw12345!', shopify_customer_id='12345',
        )
        email_taken_user.shopify_link_last_error = 'email_taken:999'
        email_taken_user.save(update_fields=['shopify_link_last_error'])

        ids = self._filtered('email_taken')
        self.assertIn(email_taken_user.id, ids)
        self.assertNotIn(self.has_error.id, ids)
        self.assertNotIn(self.linked.id, ids)
        self.assertNotIn(self.never_tried.id, ids)


class SignupCodeTests(APITestCase):
    """Flyer QR -> registration -> welcome bonus."""

    def setUp(self):
        from users.models import SignupCode

        self.url = reverse('register')
        # RegisterView reaches out to Shopify; never in tests.
        patcher = patch('users.views.ShopifyService')
        self.mock_shopify = patcher.start()
        self.addCleanup(patcher.stop)
        self.mock_shopify.return_value.link_customer_to_user.return_value = False

        # The bonus notification goes over the real outbox; stub the delivery
        # so these tests assert points, not push infrastructure.
        notify_patcher = patch('notifications.services.send_notification')
        self.mock_notify = notify_patcher.start()
        self.addCleanup(notify_patcher.stop)

        self.code = SignupCode.objects.create(
            code='FLYER-UTRECHT', label='Flyer Utrecht september', points=100
        )

    def _payload(self, **overrides):
        payload = {
            'email': 'newuser@example.com',
            'password': 'SuperSecret123!',
            'password_confirm': 'SuperSecret123!',
            'first_name': 'New',
            'last_name': 'User',
        }
        payload.update(overrides)
        return payload

    def _register(self, **overrides):
        return self.client.post(self.url, self._payload(**overrides), format='json')

    # --- normalization ---------------------------------------------------

    def test_code_is_stored_uppercase(self):
        from users.models import SignupCode

        code = SignupCode.objects.create(code='  flyer-den-bosch ', label='DB')
        self.assertEqual(code.code, 'FLYER-DEN-BOSCH')

    def test_lowercase_typed_code_matches_uppercase_qr_code(self):
        """Someone typing 'flyer-utrecht' and a QR carrying it must agree."""
        response = self._register(signup_code='flyer-utrecht')

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        user = User.objects.get(email='newuser@example.com')
        self.assertEqual(user.signup_code, self.code)

    # --- awarding ---------------------------------------------------------

    def test_valid_code_awards_points_once(self):
        from loyalty.models import PointsBalance, PointsTransaction

        response = self._register(signup_code='FLYER-UTRECHT')

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data['signup_bonus_points'], 100)

        user = User.objects.get(email='newuser@example.com')
        self.assertEqual(user.signup_code, self.code)
        self.assertEqual(user.signup_code_raw, 'FLYER-UTRECHT')
        self.assertEqual(PointsBalance.objects.get(user=user).balance, 100)
        self.assertEqual(PointsTransaction.objects.filter(user=user).count(), 1)

    def test_points_land_as_earned_without_a_shopify_order_id(self):
        """
        The shape the whole ledger agrees on: full sync's check-and-correct
        rewrites earned rows that carry a shopify_order_id.
        """
        from loyalty.models import PointsTransaction

        self._register(signup_code='FLYER-UTRECHT')
        user = User.objects.get(email='newuser@example.com')

        txn = PointsTransaction.objects.get(user=user)
        self.assertEqual(txn.transaction_type, 'earned')
        self.assertEqual(txn.points, 100)
        self.assertIsNone(txn.rule)
        self.assertFalse(txn.shopify_order_id)
        # The label reaches the app's history expander via the breakdown.
        self.assertIn('Flyer Utrecht september', txn.breakdown[0]['rule_name'])

    def test_bonus_cannot_be_awarded_twice_for_the_same_user(self):
        from loyalty.models import PointsBalance, PointsTransaction
        from users.services.signup_codes import award_signup_bonus

        self._register(signup_code='FLYER-UTRECHT')
        user = User.objects.get(email='newuser@example.com')
        self.assertIsNotNone(user.welcome_bonus_awarded_at)

        # A replayed request / retried registration must be a no-op.
        self.assertEqual(award_signup_bonus(user), 0)
        self.assertEqual(PointsBalance.objects.get(user=user).balance, 100)
        self.assertEqual(PointsTransaction.objects.filter(user=user).count(), 1)

    def test_calling_the_award_path_twice_awards_once(self):
        """The DB-level guard, exercised directly - no registration involved."""
        from loyalty.models import PointsBalance, PointsTransaction
        from users.services.signup_codes import award_signup_bonus

        user = User.objects.create_user(
            username='direct@example.com', email='direct@example.com',
            password='SuperSecret123!',
        )
        user.signup_code = self.code
        user.save(update_fields=['signup_code'])

        self.assertEqual(award_signup_bonus(user), 100)
        self.assertEqual(award_signup_bonus(user), 0)

        self.assertEqual(PointsTransaction.objects.filter(user=user).count(), 1)
        self.assertEqual(PointsBalance.objects.get(user=user).balance, 100)

    def test_the_marker_alone_stops_a_second_award(self):
        """
        Even with the grant row gone (an admin cleanup, a data migration), the
        marker must hold: the bonus is once per user, ever.
        """
        from loyalty.models import PointsBalance, ServiceGrant
        from users.services.signup_codes import award_signup_bonus

        self._register(signup_code='FLYER-UTRECHT')
        user = User.objects.get(email='newuser@example.com')
        ServiceGrant.objects.filter(dedupe_key=f'signup:{user.id}').delete()

        self.assertEqual(award_signup_bonus(user), 0)
        self.assertEqual(PointsBalance.objects.get(user=user).balance, 100)

    def test_registration_without_a_code_awards_nothing(self):
        from loyalty.models import PointsTransaction

        response = self._register()

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        user = User.objects.get(email='newuser@example.com')
        self.assertEqual(user.signup_code_raw, '')
        self.assertIsNone(user.signup_code)
        self.assertEqual(PointsTransaction.objects.filter(user=user).count(), 0)

    # --- invalid codes still create the account --------------------------

    def test_unknown_code_still_registers_and_records_the_raw_value(self):
        from loyalty.models import PointsTransaction

        response = self._register(signup_code='FLYER-TYPO')

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        user = User.objects.get(email='newuser@example.com')
        self.assertIsNone(user.signup_code)
        self.assertEqual(user.signup_code_raw, 'FLYER-TYPO')
        self.assertEqual(PointsTransaction.objects.filter(user=user).count(), 0)

    def test_expired_code_still_registers_and_records_the_raw_value(self):
        self.code.valid_until = timezone.now() - timedelta(days=1)
        self.code.save()

        response = self._register(signup_code='FLYER-UTRECHT')

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data['signup_bonus_points'], 0)
        user = User.objects.get(email='newuser@example.com')
        self.assertIsNone(user.signup_code)
        self.assertEqual(user.signup_code_raw, 'FLYER-UTRECHT')

    def test_inactive_and_not_yet_valid_codes_are_unusable(self):
        self.code.valid_from = timezone.now() + timedelta(days=7)
        self.code.save()
        self.assertEqual(self.code.check_usable(), (False, 'not yet valid'))

        self.code.valid_from = None
        self.code.is_active = False
        self.code.save()
        self.assertEqual(self.code.check_usable(), (False, 'inactive'))

    def test_max_uses_is_enforced(self):
        self.code.max_uses = 1
        self.code.save()

        first = self._register(signup_code='FLYER-UTRECHT')
        self.assertEqual(first.data['signup_bonus_points'], 100)

        second = self._register(email='second@example.com',
                                signup_code='FLYER-UTRECHT')
        self.assertEqual(second.status_code, status.HTTP_201_CREATED)
        self.assertEqual(second.data['signup_bonus_points'], 0)

        other = User.objects.get(email='second@example.com')
        self.assertIsNone(other.signup_code)
        self.assertEqual(other.signup_code_raw, 'FLYER-UTRECHT')
        self.assertEqual(self.code.signup_count, 1)

    def test_existing_account_gets_one_clear_error_pointing_at_login(self):
        """
        The welcome bonus is for NEW accounts. Someone who already has one and
        registers again must get the email error and nothing else - the code
        must not add a second, confusing error on top.
        """
        User.objects.create_user(
            username='newuser@example.com', email='newuser@example.com',
            password='SuperSecret123!',
        )

        response = self._register(signup_code='FLYER-UTRECHT')

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(list(response.data.keys()), ['email'])
        self.assertIn('log in', str(response.data['email']).lower())
        # Nothing was recorded and nothing was paid out.
        existing = User.objects.get(email='newuser@example.com')
        self.assertEqual(existing.signup_code_raw, '')
        self.assertIsNone(existing.welcome_bonus_awarded_at)

    def test_a_broken_bonus_never_costs_the_account(self):
        """The whole point of the try/except around the award."""
        with patch('users.services.signup_codes.award_signup_bonus',
                   side_effect=RuntimeError('loyalty is down')):
            response = self._register(signup_code='FLYER-UTRECHT')

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertTrue(User.objects.filter(email='newuser@example.com').exists())

    # --- public lookup endpoint ------------------------------------------

    def test_lookup_returns_points_for_a_valid_code(self):
        response = self.client.get(
            reverse('signup_code_lookup', args=['flyer-utrecht'])
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data['valid'])
        self.assertEqual(response.data['points'], 100)
        self.assertEqual(response.data['label'], 'Flyer Utrecht september')

    def test_lookup_needs_no_authentication(self):
        """It runs before the account exists."""
        self.client.force_authenticate(user=None)
        response = self.client.get(reverse('signup_code_lookup', args=['NOPE']))
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_lookup_leaks_nothing_about_an_invalid_code(self):
        self.code.is_active = False
        self.code.save()

        unknown = self.client.get(
            reverse('signup_code_lookup', args=['NOPE'])
        ).data
        inactive = self.client.get(
            reverse('signup_code_lookup', args=['FLYER-UTRECHT'])
        ).data

        expected = {'valid': False, 'label': '', 'points': 0}
        self.assertEqual(dict(unknown), expected)
        # Identical to the unknown-code answer: an anonymous caller cannot
        # probe which codes exist.
        self.assertEqual(dict(inactive), expected)

    # --- admin deliverable ------------------------------------------------

    def test_qr_url_is_the_printable_deliverable(self):
        self.assertEqual(
            self.code.qr_url,
            'https://app.houseofbeers.nl/?ref=FLYER-UTRECHT',
        )


class LinkStatusModelTests(APITestCase):
    """User.link_status — the single source of truth for the five-way
    derivation. Exercised directly on the model, not through the API, so
    the serializer tests below can stay focused on exposure/leakage."""

    def _user(self, **overrides):
        count = User.objects.count()
        defaults = {
            'username': f'linkstatus{count}@example.com',
            'email': f'linkstatus{count}@example.com',
            'password': 'pw12345!',
        }
        defaults.update(overrides)
        return User.objects.create_user(**defaults)

    def test_linked_when_shopify_customer_id_is_set(self):
        user = self._user(shopify_customer_id='123')
        self.assertEqual(user.link_status, 'linked')

    def test_needs_help_on_duplicate_error(self):
        user = self._user(shopify_link_last_error='duplicate:45')
        self.assertEqual(user.link_status, 'needs_help')

    def test_needs_help_on_phone_conflict_error(self):
        user = self._user(shopify_link_last_error='phone_conflict:9956715888978')
        self.assertEqual(user.link_status, 'needs_help')

    def test_api_error_when_last_error_is_exactly_api_error(self):
        user = self._user(shopify_link_last_error='api_error')
        self.assertEqual(user.link_status, 'api_error')

    def test_needs_phone_when_unlinked_with_no_phone_on_file(self):
        user = self._user(shopify_link_last_error='not_found')
        self.assertEqual(user.phone_e164, '')
        self.assertEqual(user.link_status, 'needs_phone')

    def test_needs_phone_when_never_even_attempted(self):
        """No shopify_link_last_error at all (never tried) is still
        unlinked-with-no-phone, same bucket as a recorded not_found."""
        user = self._user()
        self.assertEqual(user.link_status, 'needs_phone')

    def test_searching_when_unlinked_but_a_phone_is_on_file(self):
        user = self._user(
            shopify_link_last_error='not_found',
            phone='+31612345678', phone_e164='+31612345678',
        )
        self.assertEqual(user.link_status, 'searching')

    def test_linked_wins_even_with_a_stale_error_string(self):
        """shopify_customer_id is checked first - a leftover error from
        before the eventual successful link must not override 'linked'."""
        user = self._user(
            shopify_customer_id='999', shopify_link_last_error='not_found',
        )
        self.assertEqual(user.link_status, 'linked')


class LinkStatusSerializerTests(APITestCase):
    """link_status on UserSerializer, and the no-leak guarantee."""

    def setUp(self):
        self.url = reverse('user_me')

    def _login(self, user):
        self.client.force_authenticate(user=user)

    def test_linked_user_reports_linked(self):
        user = User.objects.create_user(
            username='serlinked@example.com', email='serlinked@example.com',
            password='pw12345!', shopify_customer_id='77',
        )
        self._login(user)
        response = self.client.get(self.url)
        self.assertEqual(response.data['link_status'], 'linked')

    def test_duplicate_error_reports_needs_help(self):
        user = User.objects.create_user(
            username='serneedshelp@example.com', email='serneedshelp@example.com',
            password='pw12345!',
        )
        user.shopify_link_last_error = 'duplicate:45'
        user.save(update_fields=['shopify_link_last_error'])
        self._login(user)

        response = self.client.get(self.url)
        self.assertEqual(response.data['link_status'], 'needs_help')

    def test_phone_conflict_error_reports_needs_help(self):
        user = User.objects.create_user(
            username='serphoneconflict@example.com',
            email='serphoneconflict@example.com', password='pw12345!',
        )
        user.shopify_link_last_error = 'phone_conflict:9956715888978'
        user.save(update_fields=['shopify_link_last_error'])
        self._login(user)

        response = self.client.get(self.url)
        self.assertEqual(response.data['link_status'], 'needs_help')

    def test_api_error_reports_api_error(self):
        user = User.objects.create_user(
            username='serapierror@example.com', email='serapierror@example.com',
            password='pw12345!',
        )
        user.shopify_link_last_error = 'api_error'
        user.save(update_fields=['shopify_link_last_error'])
        self._login(user)

        response = self.client.get(self.url)
        self.assertEqual(response.data['link_status'], 'api_error')

    def test_no_phone_reports_needs_phone(self):
        user = User.objects.create_user(
            username='serneedsphone@example.com', email='serneedsphone@example.com',
            password='pw12345!',
        )
        self._login(user)

        response = self.client.get(self.url)
        self.assertEqual(response.data['link_status'], 'needs_phone')

    def test_phone_on_file_reports_searching(self):
        user = User.objects.create_user(
            username='sersearching@example.com', email='sersearching@example.com',
            password='pw12345!', phone='+31612345678', phone_e164='+31612345678',
        )
        user.shopify_link_last_error = 'not_found'
        user.save(update_fields=['shopify_link_last_error'])
        self._login(user)

        response = self.client.get(self.url)
        self.assertEqual(response.data['link_status'], 'searching')

    def test_raw_link_error_never_appears_anywhere_in_the_response(self):
        """The whole point of link_status: the raw error string - which
        leaks another user's id or a Shopify customer id - must never
        reach the client, in this field or any other."""
        user = User.objects.create_user(
            username='sernoleak@example.com', email='sernoleak@example.com',
            password='pw12345!',
        )
        user.shopify_link_last_error = 'phone_conflict:9956715888978'
        user.save(update_fields=['shopify_link_last_error'])
        self._login(user)

        response = self.client.get(self.url)

        self.assertNotIn('shopify_link_last_error', response.data)
        body = str(response.data)
        self.assertNotIn('phone_conflict', body)
        self.assertNotIn('9956715888978', body)


class UserPhoneEndpointTests(APITestCase):
    """PATCH /api/users/me/phone/"""

    def setUp(self):
        self.user = User.objects.create_user(
            username='phoneendpoint@example.com', email='phoneendpoint@example.com',
            password='SuperSecret123!',
        )
        self.client.force_authenticate(user=self.user)
        self.url = reverse('user_phone')
        patcher = patch('users.views.ShopifyService')
        self.mock_shopify_cls = patcher.start()
        self.addCleanup(patcher.stop)
        self.mock_service = self.mock_shopify_cls.return_value

    def test_requires_authentication(self):
        self.client.force_authenticate(user=None)
        response = self.client.patch(
            self.url, {'phone': '+31612345678'}, format='json'
        )
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_valid_phone_is_saved_and_normalized(self):
        self.mock_service.resync_user.return_value = False

        response = self.client.patch(
            self.url, {'phone': '+31612345678'}, format='json'
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.user.refresh_from_db()
        self.assertEqual(self.user.phone, '+31612345678')
        self.assertEqual(self.user.phone_e164, '+31612345678')

    def test_plus32_number_is_accepted(self):
        self.mock_service.resync_user.return_value = False

        response = self.client.patch(
            self.url, {'phone': '+32470123456'}, format='json'
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.user.refresh_from_db()
        self.assertEqual(self.user.phone_e164, '+32470123456')

    def test_unparseable_number_is_rejected_and_phone_left_unchanged(self):
        """Deliberate contrast with RegisterSerializer: here the member is
        explicitly submitting this number to find their orders, so an
        unparseable value is a hard 400, not a silent no-op store."""
        self.user.phone = 'original'
        self.user.phone_e164 = ''
        self.user.save(update_fields=['phone', 'phone_e164'])

        response = self.client.patch(
            self.url, {'phone': 'not-a-phone-number'}, format='json'
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('phone', response.data)
        self.user.refresh_from_db()
        self.assertEqual(self.user.phone, 'original')
        self.mock_service.resync_user.assert_not_called()

    def test_triggers_a_link_attempt_and_reports_linked_true(self):
        self.mock_service.resync_user.return_value = True

        def fake_resync(user):
            user.shopify_customer_id = '555'
            return True
        self.mock_service.resync_user.side_effect = fake_resync

        response = self.client.patch(
            self.url, {'phone': '+31612345678'}, format='json'
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data['linked'])
        self.assertEqual(response.data['link_status'], 'linked')
        self.mock_service.resync_user.assert_called_once()

    def test_phone_match_with_different_email_reports_needs_help(self):
        """A phone whose Shopify match belongs to a different email must
        still result in no link - link_customer_to_user's conflict policy
        is called unmodified via resync_user."""
        def fake_resync(user):
            user.shopify_link_last_error = 'phone_conflict:9956715888978'
            return False
        self.mock_service.resync_user.side_effect = fake_resync

        response = self.client.patch(
            self.url, {'phone': '+31612345678'}, format='json'
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertFalse(response.data['linked'])
        self.assertEqual(response.data['link_status'], 'needs_help')
        # And the no-leak guarantee holds here too.
        self.assertNotIn('phone_conflict', str(response.data))

    def test_not_found_reports_searching_once_a_phone_is_on_file(self):
        def fake_resync(user):
            user.shopify_link_last_error = 'not_found'
            return False
        self.mock_service.resync_user.side_effect = fake_resync

        response = self.client.patch(
            self.url, {'phone': '+31612345678'}, format='json'
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertFalse(response.data['linked'])
        self.assertEqual(response.data['link_status'], 'searching')
