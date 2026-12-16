"""
Tests for the nightly Bierhoppen swipe-signal export
(recommendations/tasks_signals.py).

The HTTP call to the recommender is always mocked — these tests verify the
wire-shape mapping, the watermark idiom, batching, and the no-key skip, not
the actual recommender.
"""

from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from recommendations.models_guest import GuestSession, GuestSwipe
from recommendations.models_swipe import BeerSwipe, SignalExportState
from recommendations.tasks_signals import export_swipe_signals

User = get_user_model()


def _make_member(email, shopify_customer_id=''):
    return User.objects.create_user(
        email=email, password='pw12345!', username=email,
        shopify_customer_id=shopify_customer_id,
    )


def _make_beer_swipe(user, product_id, verdict=BeerSwipe.VERDICT_LIKE,
                      price='6.50', updated_at=None, boosted=False):
    swipe = BeerSwipe.objects.create(
        user=user, product_id=product_id, verdict=verdict,
        price=Decimal(price) if price is not None else None,
        deck_date=timezone.localdate(), boosted=boosted,
    )
    if updated_at is not None:
        BeerSwipe.objects.filter(pk=swipe.pk).update(updated_at=updated_at)
        swipe.refresh_from_db()
    return swipe


def _make_guest_session(claimed_by=None, token='guest-token'):
    return GuestSession.objects.create(
        token=token, deck_items=[], claimed_by=claimed_by,
        claimed_at=timezone.now() if claimed_by else None,
    )


def _make_guest_swipe(session, product_id, verdict=BeerSwipe.VERDICT_LIKE,
                       price='5.00', updated_at=None, boosted=False):
    swipe = GuestSwipe.objects.create(
        session=session, product_id=product_id, verdict=verdict,
        price=Decimal(price) if price is not None else None, boosted=boosted,
    )
    if updated_at is not None:
        GuestSwipe.objects.filter(pk=swipe.pk).update(updated_at=updated_at)
        swipe.refresh_from_db()
    return swipe


@override_settings(RECOMMENDER_API_KEY='test-key')
class SignalExportTests(TestCase):

    def setUp(self):
        SignalExportState.objects.all().delete()

    def _ok_result(self, n):
        return {'received': n, 'created': n, 'updated': 0, 'skipped': 0}

    @patch('recommendations.services.RecommendationService.push_swipe_signals')
    def test_member_row_mapped_correctly_with_shopify_customer(self, mock_push):
        mock_push.return_value = self._ok_result(1)
        user = _make_member('member@example.com', shopify_customer_id='9988')
        _make_beer_swipe(user, '1234', verdict=BeerSwipe.VERDICT_LIKE, price='6.50')

        export_swipe_signals()

        self.assertEqual(mock_push.call_count, 1)
        (batch,), _ = mock_push.call_args
        self.assertEqual(len(batch), 1)
        signal = batch[0]
        self.assertEqual(signal['user_key'], f'u:{user.id}')
        self.assertEqual(signal['shopify_id'], '1234')
        self.assertEqual(signal['verdict'], 'like')
        self.assertEqual(signal['price'], '6.50')
        self.assertEqual(signal['source'], 'member')
        self.assertTrue(signal['swiped_at'])
        # sha256('9988')
        import hashlib
        self.assertEqual(
            signal['customer_key'],
            hashlib.sha256('9988'.encode()).hexdigest(),
        )

    @patch('recommendations.services.RecommendationService.push_swipe_signals')
    def test_unlinked_member_has_empty_customer_key(self, mock_push):
        mock_push.return_value = self._ok_result(1)
        user = _make_member('unlinked@example.com', shopify_customer_id='')
        _make_beer_swipe(user, '1234')

        export_swipe_signals()

        (batch,), _ = mock_push.call_args
        self.assertEqual(batch[0]['customer_key'], '')

    @patch('recommendations.services.RecommendationService.push_swipe_signals')
    def test_boosted_flag_carried_for_member_and_guest_signals(self, mock_push):
        mock_push.return_value = self._ok_result(2)
        member = _make_member('boosted-member@example.com')
        _make_beer_swipe(member, 'boosted-1', boosted=True)
        _make_beer_swipe(member, 'normal-1', boosted=False)

        session = _make_guest_session(claimed_by=None, token='boost-guest')
        _make_guest_swipe(session, 'boosted-2', boosted=True)
        _make_guest_swipe(session, 'normal-2', boosted=False)

        export_swipe_signals()

        (batch,), _ = mock_push.call_args
        by_shopify_id = {signal['shopify_id']: signal for signal in batch}
        self.assertTrue(by_shopify_id['boosted-1']['boosted'])
        self.assertFalse(by_shopify_id['normal-1']['boosted'])
        self.assertTrue(by_shopify_id['boosted-2']['boosted'])
        self.assertFalse(by_shopify_id['normal-2']['boosted'])

    @patch('recommendations.services.RecommendationService.push_swipe_signals')
    def test_unclaimed_guest_exported_with_g_key(self, mock_push):
        mock_push.return_value = self._ok_result(1)
        session = _make_guest_session(claimed_by=None)
        _make_guest_swipe(session, '5555', verdict=BeerSwipe.VERDICT_DISLIKE, price='4.25')

        export_swipe_signals()

        (batch,), _ = mock_push.call_args
        self.assertEqual(len(batch), 1)
        signal = batch[0]
        self.assertEqual(signal['user_key'], f'g:{session.id}')
        self.assertEqual(signal['shopify_id'], '5555')
        self.assertEqual(signal['customer_key'], '')
        self.assertEqual(signal['verdict'], 'dislike')
        self.assertEqual(signal['price'], '4.25')
        self.assertEqual(signal['source'], 'guest')

    @patch('recommendations.services.RecommendationService.push_swipe_signals')
    def test_claimed_guest_session_excluded(self, mock_push):
        mock_push.return_value = self._ok_result(0)
        claimer = _make_member('claimer@example.com')
        session = _make_guest_session(claimed_by=claimer, token='claimed-token')
        _make_guest_swipe(session, '7777')

        result = export_swipe_signals()

        mock_push.assert_not_called()
        self.assertEqual(result['exported'], 0)

    @patch('recommendations.services.RecommendationService.push_swipe_signals')
    def test_watermark_excludes_old_rows(self, mock_push):
        mock_push.return_value = self._ok_result(1)
        user = _make_member('member2@example.com')
        old_time = timezone.now() - timedelta(days=5)
        _make_beer_swipe(user, 'old-1', updated_at=old_time)

        state = SignalExportState.load()
        state.last_exported_at = timezone.now() - timedelta(days=1)
        state.save()

        new_swipe = _make_beer_swipe(user, 'new-1')

        export_swipe_signals()

        (batch,), _ = mock_push.call_args
        self.assertEqual(len(batch), 1)
        self.assertEqual(batch[0]['shopify_id'], 'new-1')

    @patch('recommendations.services.RecommendationService.push_swipe_signals')
    def test_watermark_advances_only_on_success(self, mock_push):
        mock_push.return_value = self._ok_result(1)
        user = _make_member('member3@example.com')
        _make_beer_swipe(user, 'ok-1')

        export_swipe_signals()
        state = SignalExportState.load()
        self.assertIsNotNone(state.last_exported_at)
        first_watermark = state.last_exported_at

        # A later swipe, but the push now raises -> watermark must NOT move.
        mock_push.side_effect = Exception('boom')
        _make_beer_swipe(user, 'fail-1')

        # Called directly (not via apply_async), so self.retry() re-raises
        # the original exception rather than actually scheduling a retry.
        with self.assertRaises(Exception):
            export_swipe_signals()

        state.refresh_from_db()
        self.assertEqual(state.last_exported_at, first_watermark)

    @patch('recommendations.services.RecommendationService.push_swipe_signals')
    def test_batching_over_500_rows_makes_two_calls(self, mock_push):
        mock_push.return_value = self._ok_result(1)
        user = _make_member('bulk@example.com')
        BeerSwipe.objects.bulk_create([
            BeerSwipe(
                user=user, product_id=f'p{i}', verdict=BeerSwipe.VERDICT_LIKE,
                price=Decimal('3.00'), deck_date=timezone.localdate(),
            )
            for i in range(600)
        ])

        export_swipe_signals()

        self.assertEqual(mock_push.call_count, 2)
        sizes = sorted(len(call.args[0]) for call in mock_push.call_args_list)
        self.assertEqual(sizes, [100, 500])

    @patch('recommendations.services.RecommendationService.push_swipe_signals')
    @override_settings(RECOMMENDER_API_KEY='')
    def test_empty_api_key_skips_without_calling(self, mock_push):
        user = _make_member('nokey@example.com')
        _make_beer_swipe(user, 'x1')

        result = export_swipe_signals()

        mock_push.assert_not_called()
        self.assertTrue(result.get('skipped'))
