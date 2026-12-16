"""
Nightly export of Bierhoppen swipe signals (member + unclaimed guest) to the
Beer Recommender's signals endpoint.

Kept in its own module, same idiom as `tasks_swipe.py` (kept out of the
app's `tasks.py`); registered via config/celery.py's extra autodiscover.
"""

import hashlib
import logging

from celery import shared_task

from .models_swipe import BeerSwipe, SignalExportState
from .models_guest import GuestSwipe

logger = logging.getLogger(__name__)

BATCH_SIZE = 500


def _customer_key(shopify_customer_id) -> str:
    """
    Dual-signal join key — the recommender hashes order customers the same
    way, so a linked member's swipes and their Shopify order history can be
    joined without sending a raw customer id.
    """
    if not shopify_customer_id:
        return ''
    return hashlib.sha256(str(shopify_customer_id).encode()).hexdigest()


def _member_signal(row: BeerSwipe) -> dict:
    return {
        'user_key': f'u:{row.user_id}',
        'shopify_id': row.product_id,
        'customer_key': _customer_key(row.user.shopify_customer_id),
        'verdict': row.verdict,
        'price': str(row.price) if row.price is not None else None,
        'source': 'member',
        'swiped_at': row.updated_at.isoformat(),
        'boosted': bool(row.boosted),
    }


def _guest_signal(row: GuestSwipe) -> dict:
    return {
        'user_key': f'g:{row.session_id}',
        'shopify_id': row.product_id,
        'customer_key': '',
        'verdict': row.verdict,
        'price': str(row.price) if row.price is not None else None,
        'source': 'guest',
        'swiped_at': row.updated_at.isoformat(),
        'boosted': bool(row.boosted),
    }


@shared_task(bind=True, max_retries=2, default_retry_delay=120)
def export_swipe_signals(self):
    """
    Collect every BeerSwipe row and every GuestSwipe row from an UNCLAIMED
    session updated since the watermark, map to the recommender's wire shape,
    and POST in batches of BATCH_SIZE.

    Claimed guest sessions are excluded on purpose: the claim already copies
    those swipes into BeerSwipe, so exporting both would double-count the
    same verdict under two different user_keys.

    The watermark only advances after every batch in this run has succeeded;
    any failure leaves it untouched so the next run re-sends (harmless —
    the recommender's upsert on (user_key, shopify_id) is idempotent).
    """
    from django.conf import settings
    from .services import RecommendationService

    api_key = getattr(settings, 'RECOMMENDER_API_KEY', '')
    if not api_key:
        logger.warning(
            "RECOMMENDER_API_KEY is empty; skipping swipe-signal export "
            "instead of calling the recommender and collecting 403s"
        )
        return {'skipped': True, 'reason': 'no_api_key'}

    state = SignalExportState.load()
    watermark = state.last_exported_at

    member_qs = BeerSwipe.objects.select_related('user').order_by('updated_at')
    guest_qs = GuestSwipe.objects.filter(
        session__claimed_by_id__isnull=True
    ).order_by('updated_at')
    if watermark is not None:
        member_qs = member_qs.filter(updated_at__gt=watermark)
        guest_qs = guest_qs.filter(updated_at__gt=watermark)

    member_rows = list(member_qs)
    guest_rows = list(guest_qs)

    signals = [_member_signal(row) for row in member_rows]
    signals.extend(_guest_signal(row) for row in guest_rows)

    if not signals:
        logger.info("Swipe-signal export: nothing new since %s", watermark)
        return {'exported': 0, 'batches': 0}

    max_updated_at = max(
        row.updated_at for row in (member_rows + guest_rows)
    )

    service = RecommendationService()
    sent = 0
    totals = {'received': 0, 'created': 0, 'updated': 0, 'skipped': 0}
    try:
        for i in range(0, len(signals), BATCH_SIZE):
            batch = signals[i:i + BATCH_SIZE]
            result = service.push_swipe_signals(batch)
            sent += len(batch)
            for key in totals:
                totals[key] += result.get(key, 0) or 0
    except Exception as exc:
        logger.error(
            "Swipe-signal export batch failed after %d/%d signals sent; "
            "watermark left unchanged: %s", sent, len(signals), exc,
            exc_info=True,
        )
        raise self.retry(exc=exc)

    if max_updated_at is not None:
        state.last_exported_at = max_updated_at
        state.save(update_fields=['last_exported_at'])

    logger.info(
        "Swipe-signal export: %d signals sent in %d batch(es), watermark now %s "
        "(%s)", len(signals), (len(signals) + BATCH_SIZE - 1) // BATCH_SIZE,
        max_updated_at, totals,
    )
    return {'exported': len(signals), 'watermark': max_updated_at, **totals}
