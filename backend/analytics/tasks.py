import logging
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from celery import shared_task
from django.core.cache import cache
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .models import AttributedOrder

logger = logging.getLogger(__name__)

# Ready reports live a day (the dashboard shows built-at + a refresh button);
# the 'running' marker is short so a dead worker can't lock a range forever.
REVENUE_READY_TTL = 24 * 3600
REVENUE_RUNNING_TTL = 10 * 60

# Order-revenue attribution: which `attributes[source]` cart-attribute
# prefixes count as "ours" — app-driven (in-app funnels) or web-driven
# (public, unauthenticated funnels like the Bierhoppen guest funnel).
# Stored verbatim on AttributedOrder, so a NEW source under either prefix
# (app-shop, app-sixpack, web-bierhoppen, ...) needs no code change here.
ATTRIBUTED_SOURCE_PREFIXES = ('app-', 'web-')
# Re-scanned every night rather than "since last run": a paid order can
# settle a little late (payment capture lag, a retried webhook), so a
# strictly-incremental scan would miss it forever. update_or_create on
# shopify_order_id keeps the re-scan idempotent.
ATTRIBUTED_ORDER_WINDOW_DAYS = 3


def revenue_cache_key(start_date, end_date) -> str:
    """Cache key for the Shopify revenue report of an inclusive date range."""
    # v5: report shape gained the 'raffle' code category (WIN- prizes).
    return f'analytics:revenue:v5:{start_date}:{end_date}'


@shared_task
def build_revenue_report(start_date: str, end_date: str):
    """
    Build the Shopify revenue report for [start_date, end_date] (ISO dates)
    in the worker, so the dashboard never blocks on Shopify round-trips.
    """
    from users.services.shopify import ShopifyService

    key = revenue_cache_key(start_date, end_date)
    try:
        report = ShopifyService().get_app_sales_report(start_date, end_date)
    except Exception:
        logger.exception(f"Revenue report build failed for {start_date}..{end_date}")
        report = None

    if report is None:
        cache.set(
            key,
            {'status': 'failed', 'built_at': timezone.now().isoformat()},
            REVENUE_RUNNING_TTL,
        )
        return 'failed'

    cache.set(
        key,
        {'status': 'ready', 'built_at': timezone.now().isoformat(), 'data': report},
        REVENUE_READY_TTL,
    )
    return 'ready'


def _order_source(order) -> str:
    """
    The order's `source` note/cart attribute (set via the storefront cart's
    `attributes[source]=...`), or '' when absent or not one of OUR
    prefixes. Shopify's REST order resource carries cart attributes as
    `note_attributes`: `[{"name": "source", "value": "..."}]`.
    """
    for attr in order.get('note_attributes') or []:
        if (attr.get('name') or '').strip().lower() != 'source':
            continue
        value = (attr.get('value') or '').strip()
        if value.startswith(ATTRIBUTED_SOURCE_PREFIXES):
            return value
    return ''


@shared_task
def scan_attributed_orders():
    """
    Order-revenue attribution: the "do they actually buy?" number behind
    every app/web funnel (Bierhoppen, app-shop, sixpack, ...), which
    otherwise only ever sees pre-purchase signals (a swipe, a spin, a
    checkout tap recorded in OUR database) with no idea whether Shopify
    collected payment.

    Scans paid orders created in the last ATTRIBUTED_ORDER_WINDOW_DAYS days
    via ShopifyService.get_shop_orders_in_window() and upserts an
    AttributedOrder for every one whose `source` cart attribute starts with
    'app-' or 'web-', keyed on shopify_order_id (idempotent re-scan, see
    ATTRIBUTED_ORDER_WINDOW_DAYS).

    get_shop_orders_in_window() RAISES on a Shopify failure; that propagates
    here too — a silently-skipped night must surface as a failed Celery
    task, not as a quiet gap in the revenue numbers.
    """
    from users.services.shopify import ShopifyService

    end = timezone.now()
    start = end - timedelta(days=ATTRIBUTED_ORDER_WINDOW_DAYS)

    try:
        orders = ShopifyService().get_shop_orders_in_window(start, end)
    except Exception:
        logger.exception(
            "scan_attributed_orders: Shopify order scan failed for %s..%s", start, end
        )
        raise

    matched = 0
    for order in orders:
        source = _order_source(order)
        if not source:
            continue
        shopify_order_id = str(order.get('id') or '')
        if not shopify_order_id:
            continue

        created_at = parse_datetime(order.get('created_at') or '') or end
        if timezone.is_naive(created_at):
            created_at = timezone.make_aware(created_at, timezone.get_default_timezone())

        total_price = order.get('total_price')
        try:
            total = Decimal(str(total_price)) if total_price is not None else None
        except (InvalidOperation, TypeError, ValueError):
            total = None

        email = order.get('email') or (order.get('customer') or {}).get('email') or ''

        AttributedOrder.objects.update_or_create(
            shopify_order_id=shopify_order_id,
            defaults={
                'source': source[:64],
                'order_name': (order.get('name') or '')[:32],
                'total': total,
                'order_created_at': created_at,
                'customer_email': email[:254],
            },
        )
        matched += 1

    logger.info(
        "scan_attributed_orders: matched %s/%s orders in the last %sd window",
        matched, len(orders), ATTRIBUTED_ORDER_WINDOW_DAYS,
    )
    return matched
