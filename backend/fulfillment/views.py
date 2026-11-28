import logging
from datetime import date as date_cls, timedelta

from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import PickupClosure, PickupRSVP, PickupSchedule, PickupActionLog

logger = logging.getLogger(__name__)

# How far ahead members can announce a pickup. Three weekends (6 Fri/Sat
# days) — the app shows them as a 2x3 grid of date tiles.
DAYS_AHEAD = 21

# A pickup must be announced by this local hour on the DAY BEFORE: same-day
# announcements (and late next-day ones) left the warehouse no time to
# prepare the order (2026-10-01). So a date disappears from the offer at
# noon the day before, and "today" is never offered at all.
RSVP_CUTOFF_HOUR = 12


def _local_now():
    """
    Current local wall-clock time. TIME_ZONE is Europe/Amsterdam (checked),
    so Django's localtime IS store time; if that setting ever changes this
    is the one place to pin the store timezone explicitly.
    """
    return timezone.localtime()


def get_offered_days():
    """
    The pickup days currently on offer: the next DAYS_AHEAD calendar days
    whose weekday has an active PickupSchedule, minus closure dates. A day
    is offered until RSVP_CUTOFF_HOUR local on the day before it; today is
    never offered (the warehouse needs the lead time).
    """
    now = _local_now()
    today = now.date()
    horizon = today + timedelta(days=DAYS_AHEAD)

    schedules = {}
    for schedule in PickupSchedule.objects.filter(active=True):
        schedules.setdefault(schedule.weekday, schedule)
    closures = set(
        PickupClosure.objects.filter(
            date__gte=today, date__lt=horizon
        ).values_list('date', flat=True)
    )

    days = []
    for offset in range(DAYS_AHEAD):
        day = today + timedelta(days=offset)
        schedule = schedules.get(day.weekday())
        if not schedule or day in closures:
            continue
        if offset == 0:
            continue  # same-day announcements are not accepted
        if offset == 1 and now.hour >= RSVP_CUTOFF_HOUR:
            continue  # past the noon-the-day-before cutoff
        days.append({
            'date': day,
            'open_time': schedule.open_time,
            'close_time': schedule.close_time,
        })
    return days


def _parse_date(value):
    """'YYYY-MM-DD' -> date, or None on any malformed input."""
    if not isinstance(value, str):
        return None
    try:
        return date_cls.fromisoformat(value)
    except ValueError:
        return None


def _dispatch_sync(log):
    """
    Hand the Shopify sync task to Celery from a background thread, falling back
    to running it inline (same thread) when the broker is unreachable —
    local dev without Redis. The RSVP request never waits on any of this:
    with Redis down even a fast-failing .apply_async() blocks for seconds,
    and a sync failure must never fail the RSVP anyway — the log row keeps
    the failure visible in the admin.
    """
    import threading

    from django.db import connections

    from .tasks import sync_pickup_action

    log_id = log.id

    def run():
        try:
            sync_pickup_action.apply_async(args=[log_id], retry=False)
        except Exception as e:
            logger.warning(f"Celery unavailable ({e}); running pickup sync inline")
            try:
                sync_pickup_action(log_id)
            except Exception as e2:
                logger.error(f"Inline pickup sync failed for log {log_id}: {e2}")
        finally:
            connections.close_all()  # this thread's ORM connections

    threading.Thread(target=run, daemon=True, name=f'pickup-sync-{log_id}').start()


class PickupDaysView(APIView):
    """The pickup days on offer, with the caller's RSVP status per day.

    A day the member announced stays visible after the cutoff drops it from
    the offer, as a ``locked`` entry — read-only, until the date itself has
    passed (the day of pickup still shows). Without this the member's own
    confirmed choice vanished from the UI at noon the day before. The POST
    validation still only accepts offered days, so a locked day can never
    be (re-)announced.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        offered = get_offered_days()
        offered_dates = {d['date'] for d in offered}
        today = _local_now().date()
        rsvp_dates = set(
            PickupRSVP.objects.filter(
                user=request.user,
                status=PickupRSVP.STATUS_ACTIVE,
                date__gte=today,
            ).values_list('date', flat=True)
        )

        days = [
            {
                'date': d['date'],
                'open_time': d['open_time'],
                'close_time': d['close_time'],
                'rsvp': d['date'] in rsvp_dates,
                'locked': False,
            }
            for d in offered
        ]

        locked_dates = sorted(rsvp_dates - offered_dates)
        if locked_dates:
            schedules = {}
            for schedule in PickupSchedule.objects.filter(active=True):
                schedules.setdefault(schedule.weekday, schedule)
            for day in locked_dates:
                # Times are best effort: the schedule may have changed (or
                # been deactivated) since the RSVP was made — null then.
                schedule = schedules.get(day.weekday())
                days.append({
                    'date': day,
                    'open_time': schedule.open_time if schedule else None,
                    'close_time': schedule.close_time if schedule else None,
                    'rsvp': True,
                    'locked': True,
                })
            days.sort(key=lambda d: d['date'])

        return Response({
            'days': [
                {
                    'date': d['date'].isoformat(),
                    'open_time': (
                        d['open_time'].strftime('%H:%M')
                        if d['open_time'] else None
                    ),
                    'close_time': (
                        d['close_time'].strftime('%H:%M')
                        if d['close_time'] else None
                    ),
                    'rsvp': d['rsvp'],
                    'locked': d['locked'],
                }
                for d in days
            ]
        })


class PickupRSVPView(APIView):
    """Announce a pickup on an offered day. Idempotent."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        day = _parse_date(request.data.get('date'))
        if not day:
            return Response(
                {'error': 'A valid date (YYYY-MM-DD) is required.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        offered = {d['date'] for d in get_offered_days()}
        if day not in offered:
            return Response(
                {'error': 'This date is not an available pickup day.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        rsvp, created = PickupRSVP.objects.get_or_create(
            user=request.user, date=day,
        )
        if not created and rsvp.status == PickupRSVP.STATUS_ACTIVE:
            # Already announced: no-op success, no new log row.
            return Response({'date': day.isoformat(), 'rsvp': True})
        if not created:
            # Re-RSVP after cancel reactivates the same row.
            rsvp.status = PickupRSVP.STATUS_ACTIVE
            rsvp.cancelled_at = None
            rsvp.save(update_fields=['status', 'cancelled_at', 'updated_at'])

        log = PickupActionLog.objects.create(
            user=request.user, rsvp=rsvp, action='rsvp', pickup_date=day,
        )
        _dispatch_sync(log)

        from analytics.tracker import track
        track('pickup_rsvp', user=request.user, date=day.isoformat())

        return Response({'date': day.isoformat(), 'rsvp': True})


class PickupRSVPCancelView(APIView):
    """Withdraw an active pickup RSVP."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        day = _parse_date(request.data.get('date'))
        if not day:
            return Response(
                {'error': 'A valid date (YYYY-MM-DD) is required.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        rsvp = PickupRSVP.objects.filter(
            user=request.user, date=day, status=PickupRSVP.STATUS_ACTIVE,
        ).first()
        if not rsvp:
            return Response(
                {'error': 'No active pickup RSVP for this date.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        rsvp.status = PickupRSVP.STATUS_CANCELLED
        rsvp.cancelled_at = timezone.now()
        rsvp.save(update_fields=['status', 'cancelled_at', 'updated_at'])

        log = PickupActionLog.objects.create(
            user=request.user, rsvp=rsvp, action='cancel', pickup_date=day,
        )
        _dispatch_sync(log)

        from analytics.tracker import track
        track('pickup_rsvp_cancel', user=request.user, date=day.isoformat())

        return Response({'date': day.isoformat(), 'rsvp': False})
