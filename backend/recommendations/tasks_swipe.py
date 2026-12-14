"""
Celery tasks for Bierhoppen (the daily beer swipe deck).

Kept in its own module so the parallel work on `recommendations/tasks.py`
stays independent; registered via config/celery.py's extra autodiscover.
"""

import logging

from celery import shared_task
from django.contrib.auth import get_user_model
from django.db.models import F, Q

logger = logging.getLogger(__name__)


@shared_task
def recompute_taste_profiles():
    """
    Nightly distillation of raw swipes into stored UserTasteProfile rows.

    Only members whose swipes changed since their last computation are
    recomputed (or who have no profile yet), so the task stays cheap as the
    swipe table grows.
    """
    from .services_swipe import recompute_taste_profile

    User = get_user_model()
    user_ids = set(
        User.objects.filter(
            Q(beer_swipes__isnull=False)
            & (
                Q(swipe_taste_profile__isnull=True)
                | Q(swipe_taste_profile__computed_at__isnull=True)
                | Q(beer_swipes__updated_at__gt=F('swipe_taste_profile__computed_at'))
            )
        ).values_list('id', flat=True)
    )

    updated = 0
    failed = 0
    for user in User.objects.filter(id__in=user_ids):
        try:
            recompute_taste_profile(user)
            updated += 1
        except Exception as exc:
            failed += 1
            logger.warning(f"Taste profile recompute failed for user {user.id}: {exc}")

    logger.info(
        f"Bierhoppen taste profiles: {updated} recomputed, {failed} failed "
        f"({len(user_ids)} candidates)"
    )
    return {'updated': updated, 'failed': failed, 'candidates': len(user_ids)}
