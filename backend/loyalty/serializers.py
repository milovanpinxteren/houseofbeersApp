import random

from rest_framework import serializers
from .models import PointsRule, RewardCategory, Reward, PointsBalance, PointsTransaction, Redemption, Notification


class PointsRuleSerializer(serializers.ModelSerializer):
    rule_type_display = serializers.CharField(source='get_rule_type_display', read_only=True)

    class Meta:
        model = PointsRule
        fields = ['id', 'name', 'description', 'rule_type', 'rule_type_display',
                  'points', 'condition_value', 'multiplier', 'only_after_registration',
                  'is_active']


class RewardCategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = RewardCategory
        fields = ['id', 'name']


class RewardSerializer(serializers.ModelSerializer):
    reward_type_display = serializers.CharField(source='get_reward_type_display', read_only=True)
    can_redeem = serializers.SerializerMethodField()

    class Meta:
        model = Reward
        fields = ['id', 'name', 'description', 'reward_type', 'reward_type_display',
                  'points_cost', 'discount_amount', 'discount_percentage',
                  'minimum_order_value', 'is_active', 'can_redeem', 'image_url']

    def get_can_redeem(self, obj):
        request = self.context.get('request')
        if not request or not request.user.is_authenticated:
            return False
        try:
            balance = request.user.points_balance
            return balance.balance >= obj.points_cost
        except PointsBalance.DoesNotExist:
            return False


class PointsBalanceSerializer(serializers.ModelSerializer):
    class Meta:
        model = PointsBalance
        fields = ['balance', 'lifetime_earned', 'lifetime_spent', 'updated_at']


class PointsTransactionSerializer(serializers.ModelSerializer):
    transaction_type_display = serializers.CharField(source='get_transaction_type_display', read_only=True)
    reward_name = serializers.CharField(source='reward.name', read_only=True, default=None)

    class Meta:
        model = PointsTransaction
        fields = ['id', 'transaction_type', 'transaction_type_display', 'points',
                  'balance_after', 'description', 'breakdown', 'reward_name',
                  'shopify_order_name', 'created_at']


class RedemptionSerializer(serializers.ModelSerializer):
    reward_name = serializers.CharField(source='reward.name', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)

    class Meta:
        model = Redemption
        fields = ['id', 'reward', 'reward_name', 'points_spent', 'status', 'status_display',
                  'discount_code', 'discount_code_used', 'created_at', 'expires_at']


def serialize_birthday_reward(reward, config):
    """
    One birthday gift for the loyalty "Codes" tab.

    The gift's only other delivery channel is a single push notification, so a
    member who missed it has no way back to the code - this is that way back.
    `cart_url` costs no Shopify call: birthday gifts are always fixed_amount or
    percentage, and build_cart_url only queries Shopify for free_product.
    """
    from django.utils import timezone
    from .services.discounts import build_cart_url

    # Type and value, not a formatted label: the app renders the offer in the
    # member's own language, same as it does for points and transactions.
    discount_type = reward.discount_type or config.discount_type
    discount_value = reward.discount_value
    if discount_value is None:
        discount_value = config.discount_value

    return {
        'id': reward.id,
        'year': reward.year,
        'discount_code': reward.discount_code,
        'discount_type': discount_type,
        'discount_value': str(discount_value) if discount_value is not None else None,
        'cart_url': build_cart_url(reward, reward.discount_code) or None,
        'issued_at': reward.issued_at,
        'expires_at': reward.expires_at,
        'expired': bool(reward.expires_at and reward.expires_at <= timezone.now()),
        # Stamped by the daily usage sweep (check_issued_code_redemptions):
        # a code the member already used must stop showing as valid.
        'redeemed_at': reward.redeemed_at,
        'used': bool(reward.redeemed_at),
    }


def serialize_deck_gift_award(award):
    """One claimed Bierhoppen deck gift (code-bearing) for the Codes tab."""
    from django.utils import timezone

    gift = award.gift
    return {
        'id': award.id,
        'gift_name': gift.name,
        'discount_code': award.discount_code,
        'cart_url': award.cart_url or None,
        'discount_type': gift.discount_type,
        'discount_value': str(gift.discount_value) if gift.discount_value is not None else None,
        'code_expires_at': award.code_expires_at,
        'expired': bool(award.code_expires_at and award.code_expires_at <= timezone.now()),
    }


class RedeemRewardSerializer(serializers.Serializer):
    reward_id = serializers.IntegerField()


class LoyaltySummarySerializer(serializers.Serializer):
    """Summary of user's loyalty status."""
    balance = serializers.IntegerField()
    lifetime_earned = serializers.IntegerField()
    lifetime_spent = serializers.IntegerField()
    pending_redemptions = serializers.IntegerField()
    available_rewards_count = serializers.IntegerField()

class NotificationSerializer(serializers.ModelSerializer):
    notification_type_display = serializers.CharField(source='get_notification_type_display', read_only=True)
    is_read = serializers.SerializerMethodField()

    class Meta:
        model = Notification
        fields = ['id', 'title', 'message', 'notification_type', 'notification_type_display',
                  'link_url', 'link_text', 'created_at', 'is_read']

    def get_is_read(self, obj):
        request = self.context.get('request')
        if not request or not request.user.is_authenticated:
            return False
        return obj.read_by.filter(user=request.user).exists()


def serialize_campaign(campaign, progress, award):
    """
    One non-raffle campaign for /api/loyalty/campaigns/ — the in-app "Acties"
    cards. `progress` and `award` are the caller's rows (or None): a card is
    either a teaser (how to earn) or the qualified state (what you got).
    """
    qualified = bool(progress and progress.qualified_at)
    discount_expires_at = None
    if award and award.discount_code and campaign.discount_validity_days:
        from datetime import timedelta
        discount_expires_at = award.created_at + timedelta(
            days=campaign.discount_validity_days
        )
    return {
        'id': campaign.id,
        'name': campaign.name,
        'rule_sentence': campaign.rule_sentence,
        'action_type': campaign.action_type,
        'status': campaign.status,
        'window_start': campaign.window_start,
        'window_end': campaign.window_end,
        'qualified': qualified,
        'qualified_at': progress.qualified_at if qualified else None,
        'points_awarded': award.points_awarded if award else 0,
        'discount_code': (award.discount_code or None) if award else None,
        'discount_expires_at': discount_expires_at,
        # One-tap redeem link: applies the code and, for a free-product
        # campaign, puts that product in the cart (it is usually unlisted).
        'discount_cart_url': (award.cart_url or None) if award else None,
    }


def _raffle_first_name(user):
    return user.first_name or user.email.split('@')[0]


def serialize_raffle(raffle, user, entry):
    """
    One raffle as the FROZEN /api/loyalty/raffles/ shape (see
    CAMPAIGN_CONTRACT.md - the mobile app depends on it field-for-field).
    Expects `entries__user`, `winners__user` and `prizes` to be prefetched;
    `entry` is the caller's RaffleEntry or None (teaser card for
    non-entrants).

    The three prize-tier fields (`prizes`, `my_prize_name`, `winner_prizes`)
    describe a multi-prize raffle. A raffle without tiers reports them
    empty/null and the app falls back to `prize_name`, exactly as before.
    """
    campaign = raffle.campaign
    prizes = list(raffle.prizes.all())
    data = {
        'id': raffle.id,
        'campaign_id': campaign.id,
        'title': campaign.name,
        'rule_sentence': campaign.rule_sentence,
        'prize_name': raffle.prize_name,
        'prize_description': raffle.prize_description,
        'prize_image_url': raffle.prize_image_url,
        'prizes': [{
            'id': prize.id,
            'name': prize.name,
            'description': prize.description,
            'image_url': prize.image_url,
            'quantity': prize.quantity,
            'ordering': prize.ordering,
        } for prize in prizes],
        'draw_at': raffle.draw_at,
        'status': raffle.status,
        'entered': entry is not None,
        'ticket_count': entry.ticket_count if entry else 0,
        'matched_products': entry.matched_products if entry else [],
        'seen': bool(entry and entry.seen_at),
        'result_seen': bool(entry and entry.result_seen_at),
        'entrant_count': len(raffle.entries.all()),
        'entrant_first_names': None,
        'winner_first_names': None,
        'winner_prizes': None,
        'my_prize_name': None,
        'did_win': None,
        'my_code': None,
        'my_code_expires_at': None,
        'my_code_cart_url': None,
        'public_winner_names': None,
    }

    if raffle.status == 'drawn':
        # Shuffled so the reveal animation can cycle names without leaking
        # entry order; winners stay in draw order (creation pk order).
        entrant_names = [_raffle_first_name(e.user) for e in raffle.entries.all()]
        random.shuffle(entrant_names)
        winners = sorted(raffle.winners.all(), key=lambda w: w.pk)
        winner_names = [_raffle_first_name(w.user) for w in winners]
        my_win = next((w for w in winners if w.user_id == user.id), None)

        data['entrant_first_names'] = entrant_names
        data['winner_first_names'] = winner_names
        data['public_winner_names'] = winner_names
        if prizes:
            # Parallel to winner_first_names, so the reveal can show "Willem —
            # hoodie". Stays null for a tier-less raffle: there is nothing to
            # say per winner that prize_name doesn't already say.
            data['winner_prizes'] = [
                w.prize.name if w.prize_id else raffle.prize_name
                for w in winners
            ]
        data['did_win'] = my_win is not None
        if my_win:
            data['my_prize_name'] = my_win.prize.name if my_win.prize_id else None
            data['my_code'] = my_win.prize_code or None
            data['my_code_expires_at'] = my_win.code_expires_at
            data['my_code_cart_url'] = my_win.cart_url or None

    return data
