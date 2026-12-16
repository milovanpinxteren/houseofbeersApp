"""
Bierhoppen deck gifts: offering + claiming.

Mirrors the idioms used by service grants (`services/grants.py`) and campaign
qualification (`services/campaigns.py:fire_qualification`): points land as an
`earned` PointsTransaction with `rule=None` and no `shopify_order_id`; codes
go through the shared `create_discount_code()`; notifications are
best-effort via the outbox and never affect the claim itself.
"""
import logging
import random
import secrets
import string

from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)


class GiftMintFailed(Exception):
    """
    Raised by claim_gift() when a code-bearing gift's Shopify mint fails.
    The award is left OFFERED (the claim is NOT consumed); the view turns
    this into a 502 so the member can try again.
    """
    pass


def _generate_gift_code() -> str:
    # GIFT- prefix keeps the code inside ShopifyService.APP_CODE_PREFIXES
    # attribution, same idiom as HOB-/BDAY-/WIN-/SIX-.
    chars = string.ascii_uppercase + string.digits
    return 'GIFT-' + ''.join(secrets.choice(chars) for _ in range(8))


def offer_gift_for_deck(user, date):
    """
    Pick ONE eligible DeckGift for this member's deck on `date` and return
    the (created or re-used) DeckGiftAward, or None when nothing is
    eligible.

    Deterministic: a random-mode gift's roll is seeded on
    f"deckgift:{gift.id}:{user.id}:{date.isoformat()}" so rebuilding a deck
    (e.g. after a cache clear) never re-rolls a different answer.

    Precedence among eligible gifts: fixed mode before random mode, then
    lowest id.
    """
    from loyalty.models import DeckGift, DeckGiftAward

    gifts = list(DeckGift.active_for(date))
    if not gifts:
        return None

    gifts.sort(key=lambda g: (0 if g.mode == DeckGift.MODE_FIXED else 1, g.id))

    existing_by_gift = {
        award.gift_id: award
        for award in DeckGiftAward.objects.filter(user=user, gift__in=gifts)
    }
    terminal = {
        DeckGiftAward.STATUS_CLAIMED,
        DeckGiftAward.STATUS_DECLINED,
        DeckGiftAward.STATUS_DEPLETED,
    }

    for gift in gifts:
        existing = existing_by_gift.get(gift.id)
        if existing and existing.status in terminal:
            continue

        if gift.total_cap is not None:
            claimed_count = DeckGiftAward.objects.filter(
                gift=gift, status=DeckGiftAward.STATUS_CLAIMED
            ).count()
            if claimed_count >= gift.total_cap:
                continue

        if gift.mode == DeckGift.MODE_FIXED:
            eligible = True
        else:
            seed = f"deckgift:{gift.id}:{user.id}:{date.isoformat()}"
            eligible = random.Random(seed).randrange(gift.odds) == 0

        if not eligible:
            continue

        if existing:
            if existing.deck_date != date:
                existing.deck_date = date
                existing.save(update_fields=['deck_date'])
            return existing

        return DeckGiftAward.objects.create(
            gift=gift, user=user, deck_date=date,
            status=DeckGiftAward.STATUS_OFFERED,
        )

    return None


def _claim_points(gift, user, award):
    """Mirrors grants.py's _fulfil_grant points idiom."""
    from loyalty.models import PointsBalance, PointsTransaction

    balance, _ = PointsBalance.objects.select_for_update().get_or_create(user=user)
    balance.balance += gift.points
    balance.lifetime_earned += gift.points
    balance.save()

    txn = PointsTransaction.objects.create(
        user=user,
        transaction_type='earned',
        points=gift.points,
        balance_after=balance.balance,
        description=f"Bierhoppen cadeau: {gift.name}",
        breakdown=[{
            'source': 'deck_gift',
            'gift_id': gift.id,
            'gift_name': gift.name,
            'points': gift.points,
        }],
    )
    award.points_awarded = gift.points
    award.transaction = txn


def _claim_code(gift, user, award) -> bool:
    """Mint a code via the shared discount helper. True on success."""
    from loyalty.services.discounts import create_discount_code

    code = _generate_gift_code()
    result = create_discount_code(user, gift, code)
    if not result:
        return False

    award.discount_code = result.get('code') or code
    award.shopify_discount_id = str(result.get('discount_id', '') or '')
    award.cart_url = result.get('cart_url') or ''
    award.code_expires_at = result.get('expires_at')
    return True


def _notify_gift_claim(gift_id, gift_name, user_id, discount_code):
    """In-app notification via the outbox; never raises."""
    try:
        from notifications.services import send_notification
        from users.models import User

        user = User.objects.get(pk=user_id)
        send_notification(
            user,
            kind='announcement',
            title='Je cadeau staat klaar!',
            body=f'Gebruik code {discount_code} — je vindt hem in de Codes-tab van Loyalty.',
            data={'url': '/loyalty?tab=codes'},
            dedupe_key=f'deckgift:{gift_id}:{user_id}',
        )
    except Exception as e:
        logger.error(
            f"Deck gift notification failed for gift={gift_id} user={user_id}: {e}",
            exc_info=True,
        )


def claim_gift(gift_id, user):
    """
    Claim a gift. Returns the DeckGiftAward on success/idempotent re-claim,
    or None when there is nothing to claim (no award, or declined).

    Raises GiftMintFailed when a code-bearing gift's Shopify mint fails —
    the award is left OFFERED (the claim is NOT consumed) so the member can
    try again; the caller should turn this into a 502.
    """
    from loyalty.models import DeckGift, DeckGiftAward

    award = None
    with transaction.atomic():
        try:
            gift = DeckGift.objects.select_for_update().get(pk=gift_id)
        except DeckGift.DoesNotExist:
            return None

        award = (
            DeckGiftAward.objects.select_for_update()
            .filter(gift=gift, user=user)
            .first()
        )
        if award is None or award.status == DeckGiftAward.STATUS_DECLINED:
            return None

        if award.status in (DeckGiftAward.STATUS_CLAIMED, DeckGiftAward.STATUS_DEPLETED):
            return award  # idempotent re-claim

        if gift.total_cap is not None:
            claimed_count = DeckGiftAward.objects.filter(
                gift=gift, status=DeckGiftAward.STATUS_CLAIMED
            ).count()
            if claimed_count >= gift.total_cap:
                award.status = DeckGiftAward.STATUS_DEPLETED
                award.resolved_at = timezone.now()
                award.save(update_fields=['status', 'resolved_at'])
                return award

        if gift.gift_type == DeckGift.TYPE_POINTS:
            _claim_points(gift, user, award)
        else:
            minted = _claim_code(gift, user, award)
            if not minted:
                # Leave the award OFFERED — a failed Shopify mint must not
                # consume the member's claim.
                raise GiftMintFailed(f"Shopify mint failed for gift {gift.id}")

        award.status = DeckGiftAward.STATUS_CLAIMED
        award.resolved_at = timezone.now()
        award.save()

        if award.discount_code:
            transaction.on_commit(
                lambda: _notify_gift_claim(gift.id, gift.name, user.id, award.discount_code)
            )

    return award


def decline_gift(gift_id, user):
    """
    Decline an offered gift. Idempotent; declining an already-claimed award
    leaves it claimed. Returns the award, or None when there is none.
    """
    from loyalty.models import DeckGiftAward

    award = DeckGiftAward.objects.filter(gift_id=gift_id, user=user).first()
    if award is None:
        return None
    if award.status == DeckGiftAward.STATUS_OFFERED:
        award.status = DeckGiftAward.STATUS_DECLINED
        award.resolved_at = timezone.now()
        award.save(update_fields=['status', 'resolved_at'])
    return award
