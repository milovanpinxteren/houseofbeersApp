"""
One answer to "is the store open on date D, and between which hours".

Three call sites need it and they used to each do their own
`PickupSchedule.objects.filter(weekday=...)` lookup: the day offer, the
locked-dates fallback in the same view, and the evening reminder task. The
moment a second source of truth appeared (PickupOpening, for days the store
opens outside its weekly schedule) that duplication became a bug waiting to
happen — the reminder in particular would have gone quiet for exactly the
dates the new model exists to support, because a Thursday has no
PickupSchedule row and the task returned early on that.

Precedence, in order:

1. a PickupClosure on the date  -> shut, whatever else says
2. a PickupOpening on the date  -> open, with its own hours
3. the weekday's PickupSchedule -> open, with the usual hours
4. otherwise                    -> shut

Closure beating opening is deliberate: "we are shut" is the more explicit
statement, and it lets one closure row cancel a planned extra opening
without deleting it.
"""

from .models import PickupClosure, PickupOpening, PickupSchedule


class PickupCalendar:
    """Opening hours per date, from one prefetch of the three tables."""

    def __init__(self, schedules, openings, closures):
        self._schedules = schedules      # {weekday: PickupSchedule}
        self._openings = openings        # {date: PickupOpening}
        self._closures = closures        # {date}

    @classmethod
    def for_range(cls, start, end):
        """Calendar covering [start, end) — one query per table."""
        schedules = {}
        for schedule in PickupSchedule.objects.filter(active=True):
            schedules.setdefault(schedule.weekday, schedule)
        openings = {
            opening.date: opening
            for opening in PickupOpening.objects.filter(
                date__gte=start, date__lt=end)
        }
        closures = set(
            PickupClosure.objects.filter(
                date__gte=start, date__lt=end
            ).values_list('date', flat=True)
        )
        return cls(schedules, openings, closures)

    @classmethod
    def for_date(cls, day):
        """Calendar covering a single date."""
        from datetime import timedelta
        return cls.for_range(day, day + timedelta(days=1))

    def hours_for(self, day):
        """(open_time, close_time) for `day`, or None when shut."""
        if day in self._closures:
            return None
        opening = self._openings.get(day)
        if opening is not None:
            return opening.open_time, opening.close_time
        schedule = self._schedules.get(day.weekday())
        if schedule is not None:
            return schedule.open_time, schedule.close_time
        return None

    def is_open(self, day):
        return self.hours_for(day) is not None
