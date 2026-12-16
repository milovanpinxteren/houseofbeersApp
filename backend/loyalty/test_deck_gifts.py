"""
Tests for Bierhoppen deck gifts: model validation, offer/claim/decline
service logic and the RedemptionsListView 'gift_awards' exposure.

Shopify is always mocked (create_discount_code never makes a real call).
"""
from datetime import timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from loyalty.models import DeckGift, DeckGiftAward, PointsBalance, PointsTransaction
from loyalty.services.gifts import (
    GiftMintFailed,
    claim_gift,
    decline_gift,
    offer_gift_for_deck,
)

User = get_user_model()

DISCOUNTS_TARGET = 'loyalty.services.discounts.create_discount_code'
NOTIFY_TARGET = 'notifications.services.send_notification'

TODAY = timezone.localdate()
YESTERDAY = TODAY - timedelta(days=1)
TOMORROW = TODAY + timedelta(days=1)


def make_points_gift(**kwargs):
    defaults = dict(
        name='Test puntencadeau', card_title='Een cadeautje!',
        gift_type=DeckGift.TYPE_POINTS, points=50,
        mode=DeckGift.MODE_FIXED, window_start=YESTERDAY, window_end=TOMORROW,
        active=True,
    )
    defaults.update(kwargs)
    return DeckGift.objects.create(**defaults)


def make_discount_gift(**kwargs):
    defaults = dict(
        name='Test kortingscadeau', card_title='Korting!',
        gift_type=DeckGift.TYPE_DISCOUNT_CODE,
        discount_type='fixed_amount', discount_value=Decimal('5.00'),
        mode=DeckGift.MODE_FIXED, window_start=YESTERDAY, window_end=TOMORROW,
        active=True,
    )
    defaults.update(kwargs)
    return DeckGift.objects.create(**defaults)


class DeckGiftModelTests(TestCase):

    def test_random_without_terms_url_invalid(self):
        gift = make_points_gift(mode=DeckGift.MODE_RANDOM, terms_url='')
        with self.assertRaises(ValidationError):
            gift.full_clean()

    def test_random_with_terms_url_valid(self):
        gift = make_points_gift(
            mode=DeckGift.MODE_RANDOM, terms_url='https://houseofbeers.nl/voorwaarden'
        )
        gift.full_clean()  # no raise

    def test_points_gift_requires_points(self):
        gift = make_points_gift(points=0)
        with self.assertRaises(ValidationError):
            gift.full_clean()

    def test_free_product_requires_product_gid(self):
        gift = DeckGift(
            name='Gratis bier', card_title='Gratis!',
            gift_type=DeckGift.TYPE_FREE_PRODUCT,
            mode=DeckGift.MODE_FIXED, window_start=YESTERDAY, window_end=TOMORROW,
        )
        with self.assertRaises(ValidationError):
            gift.full_clean()

    def test_free_product_sets_discount_type(self):
        gift = DeckGift(
            name='Gratis bier', card_title='Gratis!',
            gift_type=DeckGift.TYPE_FREE_PRODUCT,
            discount_product_gid='gid://shopify/Product/1',
            mode=DeckGift.MODE_FIXED, window_start=YESTERDAY, window_end=TOMORROW,
        )
        gift.full_clean()
        self.assertEqual(gift.discount_type, 'free_product')

    def test_discount_code_requires_value_unless_free_shipping(self):
        gift = DeckGift(
            name='Korting', card_title='Korting!',
            gift_type=DeckGift.TYPE_DISCOUNT_CODE, discount_type='fixed_amount',
            mode=DeckGift.MODE_FIXED, window_start=YESTERDAY, window_end=TOMORROW,
        )
        with self.assertRaises(ValidationError):
            gift.full_clean()

        gift.discount_type = 'free_shipping'
        gift.full_clean()  # no raise - free_shipping doesn't need a value

    def test_active_for_respects_window(self):
        gift = make_points_gift()
        self.assertIn(gift, DeckGift.active_for(TODAY))
        self.assertNotIn(gift, DeckGift.active_for(TODAY - timedelta(days=10)))


class OfferGiftForDeckTests(TestCase):

    def setUp(self):
        self.user = User.objects.create_user(
            email='bierhopper@example.com', username='bierhopper@example.com',
            password='pw12345!',
        )

    def test_no_active_gifts_returns_none(self):
        self.assertIsNone(offer_gift_for_deck(self.user, TODAY))

    def test_fixed_gift_always_offered(self):
        gift = make_points_gift()
        award = offer_gift_for_deck(self.user, TODAY)
        self.assertIsNotNone(award)
        self.assertEqual(award.gift_id, gift.id)
        self.assertEqual(award.status, DeckGiftAward.STATUS_OFFERED)
        self.assertEqual(award.deck_date, TODAY)

    def test_outside_window_not_offered(self):
        make_points_gift(window_start=TOMORROW, window_end=TOMORROW + timedelta(days=5))
        self.assertIsNone(offer_gift_for_deck(self.user, TODAY))

    def test_inactive_gift_not_offered(self):
        make_points_gift(active=False)
        self.assertIsNone(offer_gift_for_deck(self.user, TODAY))

    def test_fixed_precedes_random(self):
        random_gift = make_points_gift(
            name='Random', mode=DeckGift.MODE_RANDOM, odds=1,
            terms_url='https://houseofbeers.nl/voorwaarden',
        )
        fixed_gift = make_points_gift(name='Fixed')
        award = offer_gift_for_deck(self.user, TODAY)
        self.assertEqual(award.gift_id, fixed_gift.id)

    def test_random_gift_deterministic_win_and_lose(self):
        gift = make_points_gift(
            name='Random', mode=DeckGift.MODE_RANDOM, odds=3,
            terms_url='https://houseofbeers.nl/voorwaarden',
        )
        # Find one winning and one losing user deterministically.
        winner = None
        loser = None
        for i in range(60):
            user = User.objects.create_user(
                email=f'roll{i}@example.com', username=f'roll{i}@example.com',
                password='pw12345!',
            )
            award = offer_gift_for_deck(user, TODAY)
            if award is not None and winner is None:
                winner = user
            if award is None and loser is None:
                loser = user
            if winner and loser:
                break

        self.assertIsNotNone(winner, "expected at least one winning roll in 60 tries")
        self.assertIsNotNone(loser, "expected at least one losing roll in 60 tries")

        # Re-running is deterministic (same seed -> same outcome).
        self.assertIsNotNone(offer_gift_for_deck(winner, TODAY))
        self.assertIsNone(offer_gift_for_deck(loser, TODAY))

    def test_terminal_award_not_reoffered(self):
        gift = make_points_gift()
        award = offer_gift_for_deck(self.user, TODAY)
        decline_gift(gift.id, self.user)
        self.assertEqual(
            offer_gift_for_deck(self.user, TOMORROW), None
        )

    def test_cap_reached_skips_gift(self):
        gift = make_points_gift(total_cap=1)
        other_user = User.objects.create_user(
            email='other@example.com', username='other@example.com', password='pw12345!',
        )
        DeckGiftAward.objects.create(
            gift=gift, user=other_user, deck_date=TODAY,
            status=DeckGiftAward.STATUS_CLAIMED,
        )
        self.assertIsNone(offer_gift_for_deck(self.user, TODAY))


class ClaimPointsGiftTests(TestCase):

    def setUp(self):
        self.user = User.objects.create_user(
            email='claimer@example.com', username='claimer@example.com',
            password='pw12345!',
        )
        self.gift = make_points_gift(points=75)
        self.award = DeckGiftAward.objects.create(
            gift=self.gift, user=self.user, deck_date=TODAY,
            status=DeckGiftAward.STATUS_OFFERED,
        )

    def test_claim_awards_points(self):
        award = claim_gift(self.gift.id, self.user)

        self.assertEqual(award.status, DeckGiftAward.STATUS_CLAIMED)
        self.assertEqual(award.points_awarded, 75)
        self.assertIsNotNone(award.resolved_at)

        balance = PointsBalance.objects.get(user=self.user)
        self.assertEqual(balance.balance, 75)
        self.assertEqual(balance.lifetime_earned, 75)

        txn = award.transaction
        self.assertEqual(txn.transaction_type, 'earned')
        self.assertIsNone(txn.rule)
        self.assertEqual(txn.shopify_order_id, '')
        self.assertEqual(txn.points, 75)
        self.assertEqual(txn.balance_after, 75)
        self.assertEqual(txn.breakdown[0]['source'], 'deck_gift')
        self.assertEqual(txn.breakdown[0]['gift_id'], self.gift.id)

    def test_idempotent_reclaim_does_not_double_award(self):
        claim_gift(self.gift.id, self.user)
        award2 = claim_gift(self.gift.id, self.user)

        self.assertEqual(award2.status, DeckGiftAward.STATUS_CLAIMED)
        balance = PointsBalance.objects.get(user=self.user)
        self.assertEqual(balance.balance, 75)
        self.assertEqual(PointsTransaction.objects.filter(user=self.user).count(), 1)

    def test_claim_with_no_award_returns_none(self):
        other_gift = make_points_gift(name='Other')
        self.assertIsNone(claim_gift(other_gift.id, self.user))

    def test_decline_then_claim_returns_none(self):
        decline_gift(self.gift.id, self.user)
        self.assertIsNone(claim_gift(self.gift.id, self.user))


class ClaimDiscountGiftTests(TestCase):

    def setUp(self):
        self.user = User.objects.create_user(
            email='coder@example.com', username='coder@example.com',
            password='pw12345!',
        )
        self.gift = make_discount_gift()
        self.award = DeckGiftAward.objects.create(
            gift=self.gift, user=self.user, deck_date=TODAY,
            status=DeckGiftAward.STATUS_OFFERED,
        )

    def test_claim_success_stores_code_and_notifies(self):
        expires = timezone.now() + timedelta(days=30)
        with patch(DISCOUNTS_TARGET) as mock_create, \
             patch(NOTIFY_TARGET) as mock_notify, \
             self.captureOnCommitCallbacks(execute=True):
            mock_create.return_value = {
                'code': 'GIFT-ABCD1234',
                'cart_url': 'https://houseofbeers.nl/discount/GIFT-ABCD1234',
                'discount_id': 'gid://shopify/DiscountCodeNode/1',
                'expires_at': expires,
            }
            mock_notify.return_value = MagicMock(id=99)
            award = claim_gift(self.gift.id, self.user)

        self.assertEqual(award.status, DeckGiftAward.STATUS_CLAIMED)
        self.assertEqual(award.discount_code, 'GIFT-ABCD1234')
        self.assertEqual(
            award.cart_url, 'https://houseofbeers.nl/discount/GIFT-ABCD1234'
        )
        self.assertEqual(award.code_expires_at, expires)

        mock_notify.assert_called_once()
        _, kwargs = mock_notify.call_args
        self.assertEqual(kwargs['dedupe_key'], f'deckgift:{self.gift.id}:{self.user.id}')

    def test_claim_failure_leaves_offered_and_raises(self):
        with patch(DISCOUNTS_TARGET) as mock_create, \
             patch(NOTIFY_TARGET) as mock_notify:
            mock_create.return_value = None
            with self.assertRaises(GiftMintFailed):
                claim_gift(self.gift.id, self.user)
            mock_notify.assert_not_called()

        self.award.refresh_from_db()
        self.assertEqual(self.award.status, DeckGiftAward.STATUS_OFFERED)
        self.assertEqual(self.award.discount_code, '')


class CapDepletionTests(TestCase):

    def test_second_claimant_gets_depleted(self):
        gift = make_discount_gift(total_cap=1)
        user1 = User.objects.create_user(
            email='first@example.com', username='first@example.com', password='pw12345!',
        )
        user2 = User.objects.create_user(
            email='second@example.com', username='second@example.com', password='pw12345!',
        )
        award1 = DeckGiftAward.objects.create(
            gift=gift, user=user1, deck_date=TODAY, status=DeckGiftAward.STATUS_OFFERED,
        )
        award2 = DeckGiftAward.objects.create(
            gift=gift, user=user2, deck_date=TODAY, status=DeckGiftAward.STATUS_OFFERED,
        )

        with patch(DISCOUNTS_TARGET) as mock_create, patch(NOTIFY_TARGET):
            mock_create.return_value = {
                'code': 'GIFT-FIRST111',
                'cart_url': '',
                'expires_at': None,
            }
            result1 = claim_gift(gift.id, user1)

        self.assertEqual(result1.status, DeckGiftAward.STATUS_CLAIMED)

        result2 = claim_gift(gift.id, user2)
        self.assertEqual(result2.status, DeckGiftAward.STATUS_DEPLETED)
        self.assertIsNotNone(result2.resolved_at)


class DeclineGiftTests(TestCase):

    def setUp(self):
        self.user = User.objects.create_user(
            email='decliner@example.com', username='decliner@example.com',
            password='pw12345!',
        )
        self.gift = make_points_gift()
        self.award = DeckGiftAward.objects.create(
            gift=self.gift, user=self.user, deck_date=TODAY,
            status=DeckGiftAward.STATUS_OFFERED,
        )

    def test_decline_offered(self):
        award = decline_gift(self.gift.id, self.user)
        self.assertEqual(award.status, DeckGiftAward.STATUS_DECLINED)
        self.assertIsNotNone(award.resolved_at)

    def test_decline_after_claim_stays_claimed(self):
        claim_gift(self.gift.id, self.user)
        award = decline_gift(self.gift.id, self.user)
        self.assertEqual(award.status, DeckGiftAward.STATUS_CLAIMED)

    def test_decline_no_award_returns_none(self):
        other_gift = make_points_gift(name='Other')
        self.assertIsNone(decline_gift(other_gift.id, self.user))


class RedemptionsListViewGiftAwardsTests(TestCase):

    def setUp(self):
        self.user = User.objects.create_user(
            email='codes@example.com', username='codes@example.com',
            password='pw12345!',
        )
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def test_claimed_discount_gift_appears_in_gift_awards(self):
        gift = make_discount_gift(name='Korting cadeau')
        DeckGiftAward.objects.create(
            gift=gift, user=self.user, deck_date=TODAY,
            status=DeckGiftAward.STATUS_CLAIMED, resolved_at=timezone.now(),
            discount_code='GIFT-XYZ99999', cart_url='https://houseofbeers.nl/discount/GIFT-XYZ99999',
        )

        response = self.client.get('/api/loyalty/redemptions/')
        self.assertEqual(response.status_code, 200)
        gift_awards = response.json()['gift_awards']
        self.assertEqual(len(gift_awards), 1)
        self.assertEqual(gift_awards[0]['discount_code'], 'GIFT-XYZ99999')
        self.assertEqual(gift_awards[0]['gift_name'], 'Korting cadeau')
        self.assertFalse(gift_awards[0]['expired'])

    def test_points_gift_not_in_gift_awards(self):
        gift = make_points_gift()
        DeckGiftAward.objects.create(
            gift=gift, user=self.user, deck_date=TODAY,
            status=DeckGiftAward.STATUS_CLAIMED, resolved_at=timezone.now(),
            points_awarded=50,
        )

        response = self.client.get('/api/loyalty/redemptions/')
        self.assertEqual(response.json()['gift_awards'], [])

    def test_offered_discount_gift_not_in_gift_awards(self):
        gift = make_discount_gift()
        DeckGiftAward.objects.create(
            gift=gift, user=self.user, deck_date=TODAY,
            status=DeckGiftAward.STATUS_OFFERED,
        )

        response = self.client.get('/api/loyalty/redemptions/')
        self.assertEqual(response.json()['gift_awards'], [])
