import logging
import time

from celery import shared_task

logger = logging.getLogger(__name__)

# Stagger between individual link attempts to respect Shopify rate limits,
# mirroring the 2s-per-user spacing loyalty.tasks.periodic_intermediate_sync
# uses. That task dispatches N separate Celery sub-tasks via
# `countdown=i * 2`; this one does the work inline in a single task run, so
# it sleeps directly between attempts instead.
RELINK_STAGGER_SECONDS = 2


@shared_task
def relink_unlinked_users():
    """
    Nightly sweep: retry the Shopify customer lookup for every user who
    still has no shopify_customer_id (NULL or '' — see
    User.objects.unlinked_from_shopify, the shared definition of "unlinked").

    This exists because find_customer_by_email used to (a) send the email
    unencoded, breaking any lookup for a `+`-tagged address, and (b) accept
    the first search result without checking it was an exact match, which
    both silently failed real customers and could link the wrong one. Users
    who hit either bug are stuck unlinked forever unless something retries
    them — the in-app sync button and registration flow only run once.

    Safe to run indefinitely: link_customer_to_user is a cheap no-op
    ('not_found') for anyone who genuinely has no Shopify account, and the
    duplicate guard inside it means this sweep can never create a second
    user pointing at a Shopify customer id someone else already holds.
    """
    from users.models import User
    from users.services import ShopifyService

    service = ShopifyService()
    users = list(User.objects.unlinked_from_shopify())

    stats = {'attempted': 0, 'linked': 0, 'not_found': 0, 'errors': 0}

    for i, user in enumerate(users):
        if i:
            time.sleep(RELINK_STAGGER_SECONDS)
        stats['attempted'] += 1
        try:
            if service.link_customer_to_user(user):
                stats['linked'] += 1
            else:
                stats['not_found'] += 1
        except Exception as e:
            logger.error(f"Relink sweep failed for {user.email}: {e}")
            stats['errors'] += 1

    logger.info(f"Nightly relink sweep complete: {stats}")
    return stats
