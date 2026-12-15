import logging
from datetime import timedelta

from celery import shared_task
from django.utils import timezone

logger = logging.getLogger(__name__)

# Local hour (Europe/Amsterdam = store time) from which the day-before
# reminder goes out. The task runs hourly and sends for every run at or
# after this hour, so a beat outage at 18:00 is caught up by the 19:00 run
# (dedupe keys make the repeats no-ops).
REMINDER_HOUR = 18

# Same spelling the campaign rule sentences use (loyalty keeps its own copy;
# the apps stay decoupled).
DUTCH_WEEKDAYS = [
    'maandag', 'dinsdag', 'woensdag', 'donderdag',
    'vrijdag', 'zaterdag', 'zondag',
]
DUTCH_MONTHS = [
    'januari', 'februari', 'maart', 'april', 'mei', 'juni',
    'juli', 'augustus', 'september', 'oktober', 'november', 'december',
]


def _local_now():
    """Current store-local time; separate so tests can freeze it."""
    return timezone.localtime()


def _dutch_date(day):
    """date -> 'vrijdag 2 oktober'."""
    return (
        f"{DUTCH_WEEKDAYS[day.weekday()]} "
        f"{day.day} {DUTCH_MONTHS[day.month - 1]}"
    )


# ignore_result: nobody reads the Celery result (the outcome lives on the
# PickupActionLog row), and WITH a result backend configured but Redis down
# (local dev) .delay() blocks ~2 minutes in the redis result-backend retry
# loop before the inline fallback can run — freezing the RSVP request.
@shared_task(bind=True, max_retries=3, default_retry_delay=60,
             ignore_result=True)
def sync_pickup_action(self, log_id):
    """
    Apply one PickupActionLog row to the customer's Shopify queue/priority
    metafields and record the outcome on the row.

    Retries 3x with 60s delay on failure; after the last attempt the row
    stays 'failed' and shows up in the admin, where the "Opnieuw
    synchroniseren met Shopify" action can re-dispatch it.
    """
    from fulfillment.models import PickupActionLog
    from fulfillment.services import shopify_sync

    try:
        log = PickupActionLog.objects.get(id=log_id)
    except PickupActionLog.DoesNotExist:
        logger.warning(f"Pickup sync: log row {log_id} no longer exists")
        return

    status, response_text = shopify_sync.push_pickup_action(log)

    log.sync_status = status
    log.sync_response = (response_text or '')[:shopify_sync.MAX_RESPONSE_CHARS]
    if status != 'skipped':
        log.sync_attempts += 1
    log.save(update_fields=[
        'sync_status', 'sync_response', 'sync_attempts', 'updated_at',
    ])

    if status == 'failed':
        logger.error(
            f"Pickup sync failed for log {log_id} "
            f"(attempt {log.sync_attempts}): {response_text[:200]}"
        )
        raise self.retry(exc=Exception(response_text[:200]))

    logger.info(f"Pickup sync {status} for log {log_id}")
    return {'log_id': log_id, 'status': status}


@shared_task(ignore_result=True)
def send_pickup_reminders():
    """
    Hourly: from REMINDER_HOUR local onwards, remind everyone with an active
    RSVP for TOMORROW that they announced a pickup. Kind 'transactional'
    (the member asked for this by RSVPing — no marketing opt-out applies);
    one reminder per user per date, guaranteed by the dedupe key.

    The one piece of automation in this app — it only sends a message,
    it never touches the Shopify queue (that stays staff-managed).
    """
    now = _local_now()
    if now.hour < REMINDER_HOUR:
        return {'skipped': 'before send hour'}

    tomorrow = now.date() + timedelta(days=1)

    from fulfillment.models import PickupRSVP
    from fulfillment.pickup_days import PickupCalendar

    # Via the calendar, not a bare weekday lookup: an extra opening day
    # (PickupOpening) has no PickupSchedule row, so the old lookup returned
    # None and this task skipped the evening before — people who had
    # announced a pickup for 24 december would have heard nothing.
    hours = PickupCalendar.for_date(tomorrow).hours_for(tomorrow)
    rsvps = (
        PickupRSVP.objects.filter(
            status=PickupRSVP.STATUS_ACTIVE, date=tomorrow,
        ).select_related('user')
    )

    if hours is None:
        # Closed tomorrow. RSVPs can predate a closure (or a schedule edit);
        # don't invite people to a closed store, but make the conflict loud
        # so staff can reach out to them.
        stranded = rsvps.count()
        if stranded:
            logger.warning(
                f"Pickup reminders: {tomorrow} is closed but {stranded} "
                f"active RSVP(s) exist for it; no reminders sent"
            )
        return {'skipped': 'store closed tomorrow', 'stranded_rsvps': stranded}

    # The later runs of the evening would re-walk every RSVP only for
    # send_notification to dedupe each one; skip the already-delivered keys
    # up front so the log counts stay truthful. (Read-only peek at the
    # outbox — sends still go through send_notification only.)
    from notifications.models import NotificationDelivery

    key_for = {
        rsvp.id: f'pickup:{rsvp.user_id}:{tomorrow.isoformat()}:reminder'
        for rsvp in rsvps
    }
    delivered = set(
        NotificationDelivery.objects.filter(
            dedupe_key__in=key_for.values(), sent_at__isnull=False,
        ).values_list('dedupe_key', flat=True)
    )

    sent = 0
    for rsvp in rsvps:
        if key_for[rsvp.id] in delivered:
            continue
        try:
            from notifications.services import send_notification

            send_notification(
                rsvp.user,
                kind='transactional',
                title='Morgen afhalen bij House of Beers',
                body=(
                    f'Je hebt aangegeven morgen ({_dutch_date(tomorrow)}) je '
                    f'bestelling af te halen. We zijn open van '
                    f'{hours[0]:%H:%M} tot {hours[1]:%H:%M} '
                    f'uur — Prior van Millstraat 2, Uden. Tot morgen!'
                ),
                data={'url': '/pickup'},
                dedupe_key=key_for[rsvp.id],
            )
            sent += 1
        except Exception:
            # One broken recipient must not stop the rest; the dedupe key
            # lets the next hourly run retry just this one.
            logger.exception(
                f"Pickup reminder failed for user {rsvp.user_id} ({tomorrow})"
            )

    if sent:
        logger.info(f"Pickup reminders: {sent} sent for {tomorrow}")
    return {'date': tomorrow.isoformat(), 'sent': sent}


# Wednesday by date.weekday() (Monday=0 ... Sunday=6) — NOT the same
# numbering cron/crontab() uses; irrelevant here since the beat entry runs
# hourly and this Python gate does the actual day/time check.
POLL_WEEKDAY = 2
POLL_SEND_HOUR = 12


@shared_task(ignore_result=True)
def send_pickup_poll():
    """
    Hourly: from Wednesday POLL_SEND_HOUR (noon) local onwards, nudge every
    member hob flagged as currently having an open pickup order to RSVP for
    this coming weekend - unless they already have an active RSVP for one
    of this weekend's offered days, or already got this week's poll.

    The audience (Shopify customer ids) is computed weekly by hob and
    pushed via the service API shortly before noon (PickupPollAudience,
    keyed by ISO week - see fulfillment/services/poll.py); this task only
    resolves those ids to app users and sends. Like the day-before
    reminder, it only sends a message - it never touches the Shopify
    queue, and it never creates or modifies any RSVP.
    """
    now = _local_now()
    if now.weekday() != POLL_WEEKDAY or now.hour < POLL_SEND_HOUR:
        return {'skipped': 'not Wednesday noon'}

    iso_year, iso_week_num, _ = now.date().isocalendar()
    iso_week = f"{iso_year}-W{iso_week_num:02d}"

    from fulfillment.models import PickupPollAudience, PickupRSVP

    audience = PickupPollAudience.objects.filter(iso_week=iso_week).first()
    if audience is None:
        logger.info(f"Pickup poll: no audience pushed yet for {iso_week}")
        return {'skipped': 'no audience for this week'}

    from fulfillment.views import get_offered_days

    offered = get_offered_days()
    # "This weekend" = whatever offered days still fall within the rest of
    # the current calendar week (today is Wednesday, so that's at most
    # Thu-Sun). Bounding on the calendar week rather than hardcoding
    # Friday/Saturday keeps this working if the schedule ever changes.
    week_end = now.date() + timedelta(days=6 - now.weekday())
    weekend_dates = [d['date'] for d in offered if d['date'] <= week_end]

    if not weekend_dates:
        logger.info(
            f"Pickup poll {iso_week}: no offered days this weekend "
            f"(closures?); nothing sent"
        )
        return {'skipped': 'no offered days this weekend'}

    ids = [str(i) for i in audience.shopify_customer_ids]
    from users.models import User

    users = list(User.objects.filter(shopify_customer_id__in=ids))
    matched_ids = {u.shopify_customer_id for u in users}
    unmatched_ids = len(set(ids) - matched_ids)

    rsvp_user_ids = set(
        PickupRSVP.objects.filter(
            status=PickupRSVP.STATUS_ACTIVE,
            date__in=weekend_dates,
            user__in=users,
        ).values_list('user_id', flat=True)
    )

    key_for = {u.id: f'pickup:poll:{u.id}:{iso_week}' for u in users}
    from notifications.models import NotificationDelivery

    already_sent = set(
        NotificationDelivery.objects.filter(
            dedupe_key__in=key_for.values(), sent_at__isnull=False,
        ).values_list('dedupe_key', flat=True)
    )

    sent = skipped_rsvp = skipped_dedupe = 0
    from notifications.services import send_notification

    for user in users:
        if user.id in rsvp_user_ids:
            skipped_rsvp += 1
            continue
        if key_for[user.id] in already_sent:
            skipped_dedupe += 1
            continue
        try:
            send_notification(
                user,
                kind='announcement',
                title='Afhalen dit weekend?',
                body=(
                    'Geef door of en wanneer je je bestelling komt ophalen. '
                    'Dat helpt ons met inpakken.'
                ),
                data={'url': '/pickup'},
                dedupe_key=key_for[user.id],
                # Never email this one: it's a weekly nudge, not something
                # worth an inbox, and push is skipped silently for members
                # without a subscription - see KIND_POLICY/EMAIL_NEVER in
                # notifications/services.py.
                email_policy='never',
            )
            sent += 1
        except Exception:
            # One broken recipient must not stop the rest; the dedupe key
            # lets next week's run (or a retry) pick up anyone missed.
            logger.exception(f"Pickup poll failed for user {user.id} ({iso_week})")

    logger.info(
        f"Pickup poll {iso_week}: sent={sent} skipped_rsvp={skipped_rsvp} "
        f"skipped_dedupe={skipped_dedupe} unmatched_ids={unmatched_ids}"
    )
    return {
        'iso_week': iso_week,
        'sent': sent,
        'skipped_rsvp': skipped_rsvp,
        'skipped_dedupe': skipped_dedupe,
        'unmatched_ids': unmatched_ids,
    }
