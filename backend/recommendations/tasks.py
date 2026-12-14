"""
Celery tasks for the recommendations app.
"""
import logging

from celery import shared_task
from django.core.cache import cache

logger = logging.getLogger(__name__)

# Cache key for the full-catalog "rich" product fetch used by the Bierhoppen
# swipe feature. 2-hour TTL matches the lean PRODUCT_CACHE_TTL warm cadence
# below (this task runs hourly) — kept as a literal constant here (not
# imported from recommendations/views.py) since the Bierhoppen views/cache
# ownership lives with a different builder right now.
RICH_PRODUCT_CACHE_KEY = 'recommendations:shopify_active_products_rich:v1'
RICH_PRODUCT_CACHE_TTL = 60 * 60 * 2


@shared_task
def refresh_random_beer_products():
    """
    Keep the random-beer product cache warm so no user request ever pays
    the multi-second paginated Shopify fetch. Runs hourly via beat (cache
    TTL is 2 hours, so the cache never goes cold between refreshes as long
    as the worker is up, even if a single run fails).

    Also warms the richer full-catalog cache for the Bierhoppen swipe
    feature (get_active_products_rich()) in the same run — same cadence
    makes sense since both read the same active-product catalog. Wrapped in
    its own try/except so a rich-fetch failure (or an error in a totally
    separate code path) can never break the lean warm above it.
    """
    from users.services.shopify import ShopifyService
    from recommendations.views import PRODUCT_CACHE_KEY, PRODUCT_CACHE_TTL

    products = ShopifyService().get_active_products()
    if products:
        cache.set(PRODUCT_CACHE_KEY, products, PRODUCT_CACHE_TTL)
        logger.info(f"Refreshed random-beer product cache: {len(products)} products")
    else:
        # Keep whatever is cached; an empty list usually means the fetch failed
        logger.warning("Random-beer product refresh returned no products; cache left as-is")

    rich_count = 0
    try:
        rich_products = ShopifyService().get_active_products_rich()
        if rich_products:
            cache.set(RICH_PRODUCT_CACHE_KEY, rich_products, RICH_PRODUCT_CACHE_TTL)
            rich_count = len(rich_products)
            logger.info(f"Refreshed rich product cache: {rich_count} products")
        else:
            # Same never-cache-empty semantics as the lean cache above: an
            # empty list usually means the fetch failed, so keep whatever is
            # already cached instead of blanking it out.
            logger.warning("Rich product refresh returned no products; cache left as-is")
    except Exception:
        logger.exception("Rich product cache refresh failed; lean cache warm unaffected")

    return {'products': len(products), 'rich_products': rich_count}


@shared_task
def refresh_app_only_products():
    """
    Keep the app-shop cache warm. Leftover-sale products tagged `app-only`
    change after each sale and as items sell out; every 30 minutes matches
    the cache TTL. An empty list is a normal state here (no leftovers) and
    is cached too.
    """
    from users.services.shopify import ShopifyService
    from recommendations.views import _app_shop_cache_ttl, APP_SHOP_CACHE_KEY

    service = ShopifyService()
    products = service.get_app_only_products()
    cache.set(APP_SHOP_CACHE_KEY, products, _app_shop_cache_ttl(service, products))
    if service.presale_fetch_failed:
        logger.warning(
            "Presale fetch failed during app-shop refresh; cached with the "
            "short TTL so it's retried soon"
        )
    logger.info(f"Refreshed app-shop cache: {len(products)} products")
    return {'products': len(products)}
