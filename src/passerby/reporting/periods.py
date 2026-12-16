"""The periods a report covers: rolling and calendar ranges, custom dates,
in the viewer's timezone; and how a chart cuts them into hours, days or
months."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from typing import TYPE_CHECKING, Literal

from sqlalchemy import func, select

from passerby.tracking.models import Visit

if TYPE_CHECKING:
    from collections.abc import Callable
    from zoneinfo import ZoneInfo

    from sqlalchemy.ext.asyncio import AsyncSession

    from passerby.projects.models import Project


# Ranges up to this long are charted by hour, up to the next by day, longer
# ones by month.
HOURLY_CHART_MAX = timedelta(days=2)


DAILY_CHART_MAX = timedelta(days=2 * 366)


ChartUnit = Literal["hour", "day", "month"]
# What a report compares its period with: the period just before, the same
# period a year earlier, or nothing.
Compare = Literal["previous", "year", "none"]
COMPARES: tuple[Compare, ...] = ("previous", "year", "none")
# A year earlier, for an hourly or daily chart: 52 weeks, so that a Monday
# is drawn against a Monday.
YEAR_OF_WEEKS = timedelta(weeks=52)


# The longest period a report or an API call covers: all of a history
# imported from older tools, and the period before it still in the calendar.
# ponytail: a report reads every row of its period, a dozen times: 12 s on
# SQLite for 200k events. Daily rollups if long periods get used often.
MAX_PERIOD = timedelta(days=50 * 366)


# No report starts earlier: nothing was tracked then, and the period before
# a report's must still fit in the calendar.
EARLIEST_DAY = date(1990, 1, 1)


@dataclass(frozen=True)
class Period:
    """A half-open time range [start, end), in UTC."""

    start: datetime
    end: datetime

    @classmethod
    def last(cls, length: timedelta, now: datetime) -> Period:
        return cls(now - length, now)

    @property
    def previous(self) -> Period:
        """The period of the same length just before this one."""
        return Period(self.start - (self.end - self.start), self.start)

    def compared(self, compare: Compare, tz: ZoneInfo) -> Period | None:
        """The period a report compares this one with (Compare). A year
        earlier is 52 weeks earlier, weekdays matching, unless the chart
        counts months: then it's the same dates of the year before; both
        on the clocks of `tz` (see earlier)."""
        if compare == "none":
            return None
        if compare == "previous":
            return self.previous
        if self.unit == "month":
            return self._moved(year_before, tz)
        return self.earlier(YEAR_OF_WEEKS, tz)

    def earlier(self, back: timedelta, tz: ZoneInfo) -> Period:
        """This period `back` earlier on the clocks of `tz`: a range from
        midnight starts at midnight still across a change of time, so that
        its days are the same weekdays."""
        return self._moved(lambda moment: moment - back, tz)

    def _moved(self, move: Callable[[datetime], datetime], tz: ZoneInfo) -> Period:
        return Period(
            move(self.start.astimezone(tz)).astimezone(UTC),
            move(self.end.astimezone(tz)).astimezone(UTC),
        )

    @property
    def with_previous(self) -> Period:
        """This period and the one before, together: what a query covers to
        count both in one pass."""
        return Period(self.previous.start, self.end)

    @property
    def unit(self) -> ChartUnit:
        """What the chart counts per: hour, day or month."""
        length = self.end - self.start
        if length <= HOURLY_CHART_MAX:
            return "hour"
        return "day" if length <= DAILY_CHART_MAX else "month"


def year_before(moment: datetime) -> datetime:
    """The same moment a year earlier; February 29 becomes the 28th."""
    try:
        return moment.replace(year=moment.year - 1)
    except ValueError:
        return moment.replace(year=moment.year - 1, day=28)


# Rolling ranges end now and don't depend on any timezone.
ROLLING_RANGES = {
    "24h": ("Last 24 hours", timedelta(hours=24)),
    "7d": ("Last 7 days", timedelta(days=7)),
    "30d": ("Last 30 days", timedelta(days=30)),
    "90d": ("Last 90 days", timedelta(days=90)),
}


# Calendar ranges start at a midnight in the viewer's timezone; "all", at
# the one before the first visit. Those past end at a midnight too.
CALENDAR_RANGES = {
    "today": "Today",
    "yesterday": "Yesterday",
    "month": "This month",
    "last-month": "Last month",
    "year": "This year",
    "last-year": "Last year",
    "all": "All time",
}


DEFAULT_RANGE = "30d"


@dataclass(frozen=True)
class RangeChoice:
    """A period as chosen in the UI: its key, its label, its bounds, and why
    the custom dates asked for were refused, if they were."""

    key: str
    label: str
    period: Period
    error: str = ""


def local_midnight(day: date, tz: ZoneInfo) -> datetime:
    return datetime.combine(day, time(), tzinfo=tz).astimezone(UTC)


def _custom_period(start: str, end: str, tz: ZoneInfo) -> Period:
    """From the first local midnight to the one after the last day. Raises
    ValueError, saying why, for dates a report can't show."""
    try:
        first, last = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError as e:
        msg = "Give both dates, as YYYY-MM-DD."
        raise ValueError(msg) from e
    if last < first:
        msg = "The period ends before it starts."
        raise ValueError(msg)
    if first < EARLIEST_DAY:
        msg = f"Nothing before {EARLIEST_DAY.year}."
        raise ValueError(msg)
    if last - first >= MAX_PERIOD:
        msg = f"A period covers at most {MAX_PERIOD.days // 366} years."
        raise ValueError(msg)
    try:
        return Period(
            local_midnight(first, tz), local_midnight(last + timedelta(days=1), tz)
        )
    except OverflowError as e:  # year 9999 has no day after
        msg = "That's too far in the future."
        raise ValueError(msg) from e


def resolve_range(
    key: str,
    tz: ZoneInfo,
    now: datetime,
    start: str = "",
    end: str = "",
    first_visit: datetime | None = None,
) -> RangeChoice:
    """The period for a range key (see ROLLING_RANGES, CALENDAR_RANGES), or
    for custom dates (key "custom", inclusive local days). Anything invalid
    falls back to the default range, with the reason for invalid dates. `now` is the request's (see
    AsyncStatsService.now): its figures agree with one another. "All time"
    starts on the day of `first_visit`, today without one."""
    today = now.astimezone(tz).date()

    if key in ROLLING_RANGES:
        label, length = ROLLING_RANGES[key]
        return RangeChoice(key, label, Period.last(length, now))
    if key in CALENDAR_RANGES:
        month, year = today.replace(day=1), today.replace(month=1, day=1)
        first_day, end_day = {  # the end's None: now
            "today": (today, None),
            "yesterday": (today - timedelta(days=1), today),
            "month": (month, None),
            "last-month": ((month - timedelta(days=1)).replace(day=1), month),
            "year": (year, None),
            "last-year": (year.replace(year=year.year - 1), year),
            "all": ((first_visit or now).astimezone(tz).date(), None),
        }[key]
        end_at = now if end_day is None else local_midnight(end_day, tz)
        period = Period(local_midnight(first_day, tz), end_at)
        return RangeChoice(key, CALENDAR_RANGES[key], period)
    if key == "custom":
        try:
            return RangeChoice(key, f"{start} to {end}", _custom_period(start, end, tz))
        except ValueError as e:
            return replace(resolve_range(DEFAULT_RANGE, tz, now), error=str(e))
    return resolve_range(DEFAULT_RANGE, tz, now)


async def choose_range(
    db: AsyncSession,
    projects: list[Project],
    key: str,
    tz: ZoneInfo,
    now: datetime,
    start: str = "",
    end: str = "",
) -> RangeChoice:
    """resolve_range for these projects: "All time" starts at their first
    visit."""
    first_visit = None
    if key == "all":
        ids = [project.id for project in projects]
        first_visit = await db.scalar(
            select(func.min(Visit.started_at)).where(Visit.project_id.in_(ids))
        )
    return resolve_range(key, tz, now, start, end, first_visit)


def _bucket(day: date, unit: ChartUnit) -> date:
    """A local day's bucket: itself, or its month's first day."""
    return day.replace(day=1) if unit == "month" else day


def regroup(
    counts: dict[datetime, int], tz: ZoneInfo, unit: ChartUnit
) -> dict[datetime | date, int]:
    """Sum counts per UTC slot into UTC hours, local days or local months.
    Hours stay UTC instants: when the clocks go back, the two local 02:00
    hours compare equal, and would merge."""
    result: dict[datetime | date, int] = {}
    for slot, count in counts.items():
        key = (
            slot.replace(minute=0)
            if unit == "hour"
            else _bucket(slot.astimezone(tz).date(), unit)
        )
        result[key] = result.get(key, 0) + count
    return result


def time_buckets(period: Period, tz: ZoneInfo) -> list[datetime | date]:
    """Every local hour, day or month the period touches."""
    last = period.end - timedelta(microseconds=1)
    if period.unit == "hour":  # UTC hours, as regroup keys them
        hour = period.start.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
        hours: list[datetime | date] = []
        while hour <= last:
            hours.append(hour)
            hour += timedelta(hours=1)
        return hours
    day, last_day = period.start.astimezone(tz).date(), last.astimezone(tz).date()
    buckets: dict[datetime | date, None] = {}  # ordered, without repeats
    while day <= last_day:
        buckets[_bucket(day, period.unit)] = None
        day += timedelta(days=1)
    return list(buckets)


def bucket_labels(period: Period, tz: ZoneInfo) -> list[str]:
    """The period's buckets (time_buckets) as a chart names them: ISO dates,
    or local ISO times for hours."""
    return [
        (b.astimezone(tz) if isinstance(b, datetime) else b).isoformat()
        for b in time_buckets(period, tz)
    ]


def chart_position(
    moment: datetime, buckets: list[datetime | date], tz: ZoneInfo
) -> float:
    """Where a moment falls on a chart whose points are `buckets` (from
    time_buckets): 0 at the first point, 1 at the last, in between in
    proportion to the time elapsed in its bucket."""
    starts = [b if isinstance(b, datetime) else local_midnight(b, tz) for b in buckets]
    if len(starts) == 1:  # a single point has no width
        return 0.0
    # The last bucket ends as long after its start as the one before it.
    ends = [*starts[1:], starts[-1] + (starts[-1] - starts[-2])]
    for i, (start, end) in enumerate(zip(starts, ends, strict=True)):
        if moment < end:
            elapsed = max(moment - start, timedelta(0)) / (end - start)
            return min((i + elapsed) / (len(starts) - 1), 1.0)
    return 1.0
