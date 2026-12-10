import logging
import time

from celery import shared_task

logger = logging.getLogger(__name__)

# Stagger between individual link attempts to respect Shopify rate limits,
# mirroring the 2s-per-user spacing loyalty.tasks.periodic_intermediate_sync
# uses. That task dispatches N separate Celery sub-tasks via
# `countdown=i * 2`; this one does the work inline in a single task run, so
# it sleeps directly between attempts instead.
#
# This spacing was calibrated for one REST call per user (email search
# only). Since phone became a second join key, one link_customer_to_user
# attempt can fire up to 6 REST searches in a row with no gap between them
# (1 email + up to 5 phone variants from users.phone.normalize_phone) before
# this stagger's sleep ever runs — so the real sustained rate is up to
# ~3 requests/second (6 calls / 2s), not ~0.5/s, against Shopify's REST
# leak rate of ~2/second (40-request burst bucket). 2s/user is no longer a
# comfortable margin under that limit by itself once users actually have
# phone numbers; it is latent today because nobody does. RELINK_REST_RETRIES
# below (opted into only here, not by sync_all_users/resync_user/
# RegisterView) is the mitigation: when the bucket does drain, a 429 is
# retried instead of immediately degrading into 'api_error' for the rest of
# the sweep. It does not remove the need to reconsider this stagger if
# sustained 429s still show up once phone numbers are live.
RELINK_STAGGER_SECONDS = 2

# Shopify REST 429 retry budget for this sweep only (see ShopifyService.
# rest_retries / _request / _paginated_request in users/services/shopify.py
# for the mechanism, and _FULFILLMENT_RETRIES there for the same opt-in-
# per-call-site idiom). A background Celery task is exactly where a few
# extra seconds of latency per throttled user doesn't matter, unlike the
# synchronous paths (RegisterView.create, the manual sync button) that
# share this same ShopifyService class and deliberately stay at the
# retries-off default.
RELINK_REST_RETRIES = 3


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

    service = ShopifyService(rest_retries=RELINK_REST_RETRIES)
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
