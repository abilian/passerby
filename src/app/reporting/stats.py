"""Report figures for a project, computed from raw visits and events.

Excluded visits (bots, datacenters…) and their events are left out of
every figure, except the filtering report.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, fields, replace
from datetime import UTC, date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import parse_qs
from zoneinfo import ZoneInfo

from sqlalchemy import (
    Float,
    Integer,
    Select,
    case,
    cast,
    distinct,
    exists,
    func,
    literal_column,
    select,
)

from app.projects.models import Site
from app.tracking.models import Event, EventType, Visit

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.sql import ColumnElement

    from app.projects.models import Project

UTC_ZONE = ZoneInfo("UTC")
RESULTS_LIMIT = 10
# Rows on a page of a table's details.
BREAKDOWN_PAGE = 100
# The report's tables that have a page of details.
BreakdownTable = Literal[
    "pages",
    "entry-pages",
    "referrers",
    "campaigns",
    "sites",
    "countries",
    "browsers",
    "systems",
    "devices",
]
SECONDS_PER_DAY = 86400.0
ONLINE_WINDOW = timedelta(minutes=5)
# The overview's sparklines: visits per day over this many days.
SPARK_DAYS = 30
# A visit's page views happen within this long of its start (the daily salt
# ends native visits at midnight UTC). Bounds the filters' subqueries.
MAX_VISIT_LENGTH = timedelta(days=1)
# Ranges up to this long are charted by hour, up to the next by day, longer
# ones by month.
HOURLY_CHART_MAX = timedelta(days=2)
DAILY_CHART_MAX = timedelta(days=2 * 366)
ChartUnit = Literal["hour", "day", "month"]
# The longest period a report or an API call covers: all of a history
# imported from older tools, and the period before it still in the calendar.
# ponytail: a report reads every row of its period, a dozen times: 12 s on
# SQLite for 200k events. Daily rollups if long periods get used often.
MAX_PERIOD = timedelta(days=50 * 366)
# Counts are made per slot of this length, in UTC: every timezone's offset
# is a whole number of them, so local days are exact.
SLOT_MINUTES = 15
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


# Rolling ranges end now and don't depend on any timezone.
ROLLING_RANGES = {
    "24h": ("Last 24 hours", timedelta(hours=24)),
    "7d": ("Last 7 days", timedelta(days=7)),
    "30d": ("Last 30 days", timedelta(days=30)),
    "90d": ("Last 90 days", timedelta(days=90)),
}
# Calendar ranges start at a midnight in the viewer's timezone; "all", at
# the one before the first visit.
CALENDAR_RANGES = {
    "today": "Today",
    "yesterday": "Yesterday",
    "month": "This month",
    "all": "All time",
}
DEFAULT_RANGE = "30d"


@dataclass(frozen=True)
class Breakdown:
    """A page of one of the report's tables, in full: rows of {value,
    count, previous}, the total of all the table's rows, and whether more
    rows follow."""

    rows: list[dict[str, Any]]
    total: int
    more: bool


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
        first_day = {
            "today": today,
            "yesterday": today - timedelta(days=1),
            "month": today.replace(day=1),
            "all": (first_visit or now).astimezone(tz).date(),
        }[key]
        end_at = local_midnight(today, tz) if key == "yesterday" else now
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


@dataclass(frozen=True)
class Filters:
    """What a report is narrowed to. Empty fields don't filter.

    Page-level filters (site, page, referrer) keep the matching page views,
    and the visits that include one. Visitor-level filters (country,
    device, browser, os, and event: the visits that sent that custom event)
    keep the matching visits and their page views.
    """

    site: str = ""
    page: str = ""
    referrer: str = ""
    country: str = ""
    device: str = ""
    browser: str = ""
    os: str = ""
    event: str = ""

    @classmethod
    def from_query(cls, params: Mapping[str, str]) -> Filters:
        return cls(**{name: params.get(name, "") for name in FILTER_NAMES})

    def active(self) -> dict[str, str]:
        """The filters in use, by query parameter name."""
        return {name: value for name in FILTER_NAMES if (value := getattr(self, name))}

    def event_conditions(self) -> list[Any]:
        conditions = []
        if self.site:
            site_id = select(Site.id).where(Site.hostname == self.site)
            conditions.append(Event.site_id == site_id.scalar_subquery())
        if self.page:
            conditions.append(Event.path == self.page)
        if self.referrer:
            conditions.append(Event.referrer_host == self.referrer)
        return conditions

    def visit_conditions(self) -> list[Any]:
        columns = {
            "country": Visit.country,
            "device": Visit.device_type,
            "browser": Visit.browser,
            "os": Visit.os,
        }
        conditions: list[ColumnElement[bool]] = [
            column == value
            for name, column in columns.items()
            if (value := getattr(self, name))
        ]
        if self.event:
            # Correlated, so the visit's own events are looked up by its id.
            conditions.append(
                exists().where(
                    Event.visit_id == Visit.id,
                    Event.type == EventType.CUSTOM,
                    Event.name == self.event,
                )
            )
        return conditions


FILTER_NAMES = [field.name for field in fields(Filters)]
NO_FILTERS = Filters()


@dataclass(frozen=True)
class Summary:
    """A project's headline figures over a period."""

    visits: int = 0
    pageviews: int = 0
    pageviews_per_visit: float | None = None
    bounce_rate_pct: float | None = None
    avg_visit_duration: float | None = None


def summarize(
    visits: int, bounces: int | None, avg_duration: float | None, pageviews: int
) -> Summary:
    """Headline figures from their aggregates: the one place that turns
    counts into rates."""
    return Summary(
        visits=visits,
        pageviews=pageviews,
        pageviews_per_visit=pageviews / visits if visits else None,
        bounce_rate_pct=_pct(bounces or 0, visits),
        avg_visit_duration=avg_duration,
    )


@dataclass(frozen=True)
class Headline(Summary):
    """A report's headline figures: a Summary, and how long pages took to
    load (in milliseconds)."""

    avg_load_time: float | None = None


Table = list[dict[str, Any]]  # rows of {"value", "count"}, the largest first


@dataclass(frozen=True)
class Report(Headline):
    """Every figure of a project's report (get_stats): its headline figures,
    the period before's (`compare`), its tables and its charts. Tables only
    a filter asks for (`referrer_urls`, `event_properties`) are empty
    otherwise."""

    compare: Headline = Headline()
    currently_online: int = 0
    excluded: int = 0
    pages: Table = field(default_factory=list)
    entry_pages: Table = field(default_factory=list)
    campaigns: Table = field(default_factory=list)
    referrers: Table = field(default_factory=list)
    referrer_urls: Table = field(default_factory=list)
    hostnames: Table = field(default_factory=list)
    countries: Table = field(default_factory=list)
    browsers: Table = field(default_factory=list)
    operating_systems: Table = field(default_factory=list)
    device_types: Table = field(default_factory=list)
    events: Table = field(default_factory=list)
    # One {"key", "rows"} per property of the event filtered on.
    event_properties: list[dict[str, Any]] = field(default_factory=list)
    chart: dict[str, Any] = field(default_factory=dict)
    chart_previous: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SiteShare:
    """A site's part of its project's traffic: the visits with a page view
    on it, in the period and the one before, and its page views."""

    hostname: str
    visits: int
    prev_visits: int
    pageviews: int


@dataclass(frozen=True)
class Overview(Summary):
    """What the overview shows of a project, besides its headline figures:
    the period before, the visits left out of both, who is online, when it
    was last visited, the network most of its left-out visits came from,
    its visits per day (SPARK_DAYS of them), and its sites."""

    previous: Summary = Summary()
    excluded: int = 0
    prev_excluded: int = 0
    online: int = 0
    last_seen: datetime | None = None
    top_excluded_network: tuple[int, str, int] | None = None
    spark: tuple[int, ...] = ()
    sites: tuple[SiteShare, ...] = ()


# What the report's tables count: page views per value of a page view's
# column, or visits per value of a visit's.
EVENT_COLUMNS: dict[str, Any] = {
    "pages": Event.path,
    "referrers": Event.referrer_host,
    "sites": Site.hostname,
}
VISIT_COLUMNS: dict[str, Any] = {
    "countries": Visit.country,
    "browsers": Visit.browser,
    "systems": Visit.os,
    "devices": Visit.device_type,
}


class AsyncStatsService:
    """A request's figures. `now` is read once, when the request starts, so
    that its figures agree with one another (and tests can fix it)."""

    def __init__(self, session: AsyncSession, now: datetime) -> None:
        self.session = session
        self.now = now

    @property
    def _dialect(self) -> str:
        return self.session.get_bind().dialect.name

    async def get_stats(
        self,
        project: Project,
        period: Period,
        tz: ZoneInfo = UTC_ZONE,
        filters: Filters = NO_FILTERS,
    ) -> Report:
        """Every figure of a project's report, plus the previous period's
        headline figures for comparison."""
        current, previous = await self._headlines(project, period, filters)
        online = (await self._online([project.id])).get(project.id, 0)
        # Left out of every figure above, under the same filters.
        excluded = await self._scalar(
            self._visits(
                select(func.count(Visit.id)), period, project, filters, excluded=True
            )
        )
        # The previous period's visits, drawn under this period's as a ghost line.
        previous_chart = await self._chart(project, period.previous, tz, filters)

        async def top(table: BreakdownTable) -> list[dict[str, Any]]:
            return await self._top(self._counts(table, project, period, filters))

        counts = await self._campaign_counts(project, period, filters)
        return Report(
            **vars(current),
            compare=previous,
            currently_online=online,
            excluded=excluded,
            pages=await top("pages"),
            entry_pages=await top("entry-pages"),
            campaigns=[
                {"value": name, "count": count}
                for name, count in _most_frequent(counts)[:RESULTS_LIMIT]
            ],
            referrers=await top("referrers"),
            referrer_urls=await self._top(
                self._event_counts(Event.referrer, project, period, filters)
            )
            if filters.referrer
            else [],
            hostnames=await top("sites"),
            countries=await top("countries"),
            browsers=await top("browsers"),
            operating_systems=await top("systems"),
            device_types=await top("devices"),
            events=await self._custom_events(project, period, filters),
            event_properties=await self._event_properties(project, period, filters)
            if filters.event
            else [],
            chart=await self._chart(project, period, tz, filters),
            chart_previous={
                "visits": previous_chart["visits"],
                "pageviews": previous_chart["pageviews"],
            },
        )

    async def get_filtering(
        self, project: Project, period: Period, sample_size: int = 50
    ) -> dict[str, Any]:
        """What the filters left out of a project's reports, and why.

        Also the networks of counted visits: a hosting provider showing up
        there belongs in the datacenter list.
        """

        def started_in_period(stmt: Select[Any]) -> Select[Any]:
            return (
                stmt.where(Visit.project_id == project.id)
                .where(Visit.started_at >= period.start)
                .where(Visit.started_at < period.end)
            )

        excluded = Visit.excluded_reason.is_not(None)
        by_reason = await self.session.execute(
            started_in_period(select(Visit.excluded_reason, func.count(Visit.id)))
            .group_by(Visit.excluded_reason)
            .order_by(func.count(Visit.id).desc())
        )
        counts = dict(by_reason.tuples().all())
        total = sum(counts.values())

        def networks(*where: Any) -> Select[Any]:
            network = select(
                Visit.asn.label("asn"),
                Visit.asn_org.label("org"),
                func.count(Visit.id).label("count"),
            )
            return (
                started_in_period(network)
                .where(Visit.asn.is_not(None), *where)
                .group_by(Visit.asn, Visit.asn_org)
                .order_by(func.count(Visit.id).desc(), Visit.asn)
                .limit(RESULTS_LIMIT)
            )

        return {
            "total": total,
            "counted": counts.pop(None, 0),
            "by_reason": [
                {"reason": reason, "count": count, "pct": _pct(count, total)}
                for reason, count in counts.items()
            ],
            "excluded_networks": [
                dict(row._mapping)
                for row in await self.session.execute(networks(excluded))
            ],
            "counted_networks": [
                dict(row._mapping)
                for row in await self.session.execute(
                    networks(Visit.excluded_reason.is_(None))
                )
            ],
            # Spam the lists miss shows up among the counted referrers.
            "counted_referrers": await self._top(
                self._counts("referrers", project, period, NO_FILTERS)
            ),
            "sample": list(
                await self.session.scalars(
                    started_in_period(select(Visit))
                    .where(excluded)
                    .order_by(Visit.started_at.desc())
                    .limit(sample_size)
                )
            ),
        }

    async def get_summaries(
        self, projects: Sequence[Project], period: Period
    ) -> dict[UUID, Summary]:
        """Headline figures for many projects, in a fixed number of queries."""
        ids = [project.id for project in projects]
        if not ids:
            return {}

        visit_rows = await self.session.execute(
            self._visits(
                select(
                    Visit.project_id,
                    func.count(Visit.id),
                    func.sum(case((Visit.is_bounce, 1), else_=0)),
                    func.avg(self._duration_seconds()),
                ),
                period,
            )
            .where(Visit.project_id.in_(ids))
            .group_by(Visit.project_id)
        )
        visits = {
            pid: (count, bounces, duration)
            for pid, count, bounces, duration in visit_rows.tuples()
        }
        pageview_rows = await self.session.execute(
            self._events(select(Event.project_id, func.count(Event.id)), period)
            .where(Event.project_id.in_(ids))
            .group_by(Event.project_id)
        )
        pageviews = dict(pageview_rows.tuples().all())

        summaries = {}
        for project_id in ids:
            count, bounces, duration = visits.get(project_id, (0, 0, None))
            views = pageviews.get(project_id, 0)
            summaries[project_id] = summarize(count, bounces, duration, views)
        return summaries

    async def get_overview(
        self, projects: Sequence[Project], period: Period, tz: ZoneInfo
    ) -> dict[UUID, Overview]:
        """What the overview shows of each project (see Overview). The visits
        per day cover the last SPARK_DAYS days, whatever the period: a trend
        for the eye, not a figure to read."""
        if not projects:
            return {}
        ids = [project.id for project in projects]
        current = await self.get_summaries(projects, period)
        previous = await self.get_summaries(projects, period.previous)
        excluded = await self._excluded(ids, period)
        online = await self._online(ids)
        spark = await self._spark(ids, tz)
        sites = await self._sites(ids, period)
        last_seen = await self._last_seen(ids)
        top_network = await self._top_excluded_networks(ids, period)
        return {
            pid: Overview(
                **vars(current[pid]),
                previous=previous[pid],
                excluded=excluded.get(pid, (0, 0))[0],
                prev_excluded=excluded.get(pid, (0, 0))[1],
                online=online.get(pid, 0),
                last_seen=last_seen.get(pid),
                top_excluded_network=top_network.get(pid),
                spark=spark[pid],
                sites=sites[pid],
            )
            for pid in ids
        }

    async def _excluded(
        self, ids: list[UUID], period: Period
    ) -> dict[UUID, tuple[int, int]]:
        """Each project's visits left out, in the period and the one before,
        in one pass."""
        both = period.with_previous
        now = Visit.started_at >= period.start
        rows = await self.session.execute(
            select(
                Visit.project_id,
                func.count(case((now, Visit.id))),
                func.count(case((~now, Visit.id))),
            )
            .where(Visit.project_id.in_(ids))
            .where(Visit.excluded_reason.is_not(None))
            .where(Visit.started_at >= both.start, Visit.started_at < both.end)
            .group_by(Visit.project_id)
        )
        return {pid: (n, prev) for pid, n, prev in rows.tuples()}

    async def _online(self, ids: list[UUID]) -> dict[UUID, int]:
        """Each project's counted visits seen in the last ONLINE_WINDOW."""
        rows = await self.session.execute(
            select(Visit.project_id, func.count(Visit.id))
            .where(Visit.project_id.in_(ids))
            .where(Visit.excluded_reason.is_(None))
            .where(Visit.last_seen_at > self.now - ONLINE_WINDOW)
            .group_by(Visit.project_id)
        )
        return dict(rows.tuples().all())

    async def _spark(
        self, ids: list[UUID], tz: ZoneInfo
    ) -> dict[UUID, tuple[int, ...]]:
        """Each project's visits per local day, over the last SPARK_DAYS."""
        today = self.now.astimezone(tz).date()
        spark_period = Period(
            local_midnight(today - timedelta(days=SPARK_DAYS - 1), tz), self.now
        )
        hour = self._utc_slot(Visit.started_at)
        rows = await self.session.execute(
            self._visits(
                select(Visit.project_id, hour, func.count(Visit.id)), spark_period
            )
            .where(Visit.project_id.in_(ids))
            .group_by(Visit.project_id, hour)
        )
        hourly: dict[UUID, dict[datetime, int]] = {pid: {} for pid in ids}
        for pid, utc_hour, count in rows.tuples():
            hourly[pid][_as_utc(utc_hour)] = count
        days = time_buckets(spark_period, tz)
        spark = {}
        for pid in ids:
            daily = regroup(hourly[pid], tz, "day")
            spark[pid] = tuple(daily.get(day, 0) for day in days)
        return spark

    async def _sites(
        self, ids: list[UUID], period: Period
    ) -> dict[UUID, tuple[SiteShare, ...]]:
        """Each project's sites, the busiest first."""
        both = period.with_previous
        event_now = Event.occurred_at >= period.start
        rows = await self.session.execute(
            self._events(
                select(
                    Site.project_id,
                    Site.hostname,
                    func.count(distinct(case((event_now, Event.visit_id)))),
                    func.count(distinct(case((~event_now, Event.visit_id)))),
                    func.count(case((event_now, Event.id))),
                ),
                both,
            )
            .join(Site, Site.id == Event.site_id)
            .where(Event.project_id.in_(ids))
            .group_by(Site.project_id, Site.hostname)
        )
        sites: dict[UUID, list[SiteShare]] = {pid: [] for pid in ids}
        for pid, hostname, visits, prev_visits, pageviews in rows.tuples():
            sites[pid].append(SiteShare(hostname, visits, prev_visits, pageviews))
        return {
            pid: tuple(sorted(found, key=lambda site: (-site.visits, site.hostname)))
            for pid, found in sites.items()
        }

    async def _last_seen(self, ids: list[UUID]) -> dict[UUID, datetime]:
        """When each project was last visited, whatever the period: a tracker
        gone silent shows here first."""
        rows = await self.session.execute(
            select(Visit.project_id, func.max(Visit.last_seen_at))
            .where(Visit.project_id.in_(ids))
            .where(Visit.excluded_reason.is_(None))
            .group_by(Visit.project_id)
        )
        return {pid: _as_utc(moment) for pid, moment in rows.tuples() if moment}

    async def _top_excluded_networks(
        self, ids: list[UUID], period: Period
    ) -> dict[UUID, tuple[int, str, int]]:
        """The network most of each project's left-out visits came from: its
        number, its name, and how many visits; on a tie, the lowest number."""
        rows = await self.session.execute(
            select(Visit.project_id, Visit.asn, Visit.asn_org, func.count(Visit.id))
            .where(Visit.project_id.in_(ids))
            .where(Visit.excluded_reason.is_not(None), Visit.asn.is_not(None))
            .where(Visit.started_at >= period.start, Visit.started_at < period.end)
            .group_by(Visit.project_id, Visit.asn, Visit.asn_org)
        )
        top: dict[UUID, tuple[int, str, int]] = {}
        for pid, asn, org, count in rows.tuples():
            if asn is None:  # filtered out above; the column's type allows it
                continue
            best = top.get(pid)
            if best is None or (count, -asn) > (best[2], -best[0]):
                top[pid] = (asn, org, count)
        return top

    async def get_visit_paths(
        self, visit_ids: Sequence[UUID]
    ) -> dict[UUID, dict[str, Any]]:
        """For each visit, what its page views say: how many there were, the
        page it started on, and where it came from. For one page of the
        visit log, so a handful of rows each."""
        rows = await self.session.execute(
            select(Event.visit_id, Event.path, Event.referrer_host)
            .where(Event.visit_id.in_(visit_ids))
            .where(Event.type == EventType.PAGEVIEW)
            .order_by(Event.visit_id, Event.occurred_at)
        )
        paths: dict[UUID, dict[str, Any]] = {}
        for visit_id, path, referrer in rows.tuples():
            if visit_id in paths:
                paths[visit_id]["pages"] += 1
            else:
                paths[visit_id] = {"pages": 1, "entry": path, "referrer": referrer}
        return paths

    # Query building blocks

    @staticmethod
    def _visits(
        stmt: Select[Any],
        period: Period,
        project: Project | None = None,
        filters: Filters = NO_FILTERS,
        *,
        excluded: bool = False,
    ) -> Select[Any]:
        """Counted visits started in the period (or, with `excluded`, the
        visits left out)."""
        left_out = Visit.excluded_reason.is_not(None)
        stmt = (
            stmt.where(left_out if excluded else ~left_out)
            .where(Visit.started_at >= period.start)
            .where(Visit.started_at < period.end)
        )
        if project is not None:
            stmt = stmt.where(Visit.project_id == project.id)
        stmt = stmt.where(*filters.visit_conditions())
        if event_conditions := filters.event_conditions():
            # Visits with at least one matching page view.
            matching = select(Event.visit_id).where(
                *event_conditions,
                Event.occurred_at >= period.start,
                Event.occurred_at < period.end + MAX_VISIT_LENGTH,
            )
            if project is not None:
                matching = matching.where(Event.project_id == project.id)
            stmt = stmt.where(Visit.id.in_(matching))
        return stmt

    @staticmethod
    def _events(
        stmt: Select[Any],
        period: Period,
        project: Project | None = None,
        filters: Filters = NO_FILTERS,
    ) -> Select[Any]:
        """Page views in the period, from counted visits."""
        stmt = (
            stmt.where(Event.excluded.is_(False))
            .where(Event.type == EventType.PAGEVIEW)
            .where(Event.occurred_at >= period.start)
            .where(Event.occurred_at < period.end)
        )
        if project is not None:
            stmt = stmt.where(Event.project_id == project.id)
        stmt = stmt.where(*filters.event_conditions())
        if visit_conditions := filters.visit_conditions():
            # Page views from matching visits.
            matching = select(Visit.id).where(
                *visit_conditions,
                Visit.started_at >= period.start - MAX_VISIT_LENGTH,
                Visit.started_at < period.end,
            )
            if project is not None:
                matching = matching.where(Visit.project_id == project.id)
            stmt = stmt.where(Event.visit_id.in_(matching))
        return stmt

    async def _scalar(self, stmt: Select[Any]) -> Any:
        return (await self.session.execute(stmt)).scalar()

    async def _headlines(
        self, project: Project, period: Period, filters: Filters
    ) -> tuple[Headline, Headline]:
        """Headline figures for the period and the one before it.

        One pass over each table covers both periods: aggregates are split
        by period with CASE, rather than running every query twice.
        """
        both = period.with_previous
        visit_now = Visit.started_at >= period.start
        event_now = Event.occurred_at >= period.start
        duration = self._duration_seconds()

        def visit_figures(now: Any) -> list[Any]:
            return [
                func.count(case((now, Visit.id))),
                func.sum(case((now & Visit.is_bounce, 1), else_=0)),
                func.avg(case((now, duration))),
            ]

        def event_figures(now: Any) -> list[Any]:
            return [
                func.count(case((now, Event.id))),
                func.avg(case((now, Event.load_time))),
            ]

        visit_row = (
            await self.session.execute(
                self._visits(
                    select(*visit_figures(visit_now), *visit_figures(~visit_now)),
                    both,
                    project,
                    filters,
                )
            )
        ).one()
        event_row = (
            await self.session.execute(
                self._events(
                    select(*event_figures(event_now), *event_figures(~event_now)),
                    both,
                    project,
                    filters,
                )
            )
        ).one()

        def headline(visits: Any, events: Any) -> Headline:
            (count, bounces, duration), (views, load_time) = visits, events
            summary = summarize(count, bounces, duration, views)
            return Headline(**vars(summary), avg_load_time=load_time)

        return (
            headline(visit_row[:3], event_row[:2]),
            headline(visit_row[3:], event_row[2:]),
        )

    def _duration_seconds(self) -> Any:
        """Visit duration in seconds; each dialect needs its own expression."""
        if self._dialect == "postgresql":
            # EXTRACT is numeric on PostgreSQL: a float, as on SQLite.
            return cast(
                func.extract("epoch", Visit.last_seen_at - Visit.started_at), Float
            )
        return (
            func.julianday(Visit.last_seen_at) - func.julianday(Visit.started_at)
        ) * SECONDS_PER_DAY

    def _utc_slot(self, column: Any) -> Any:
        """Truncate a timestamp to its UTC slot (SLOT_MINUTES).

        The only dialect-specific piece of the reports: everything else
        about time is done in Python from these counts.
        """
        if self._dialect == "postgresql":
            utc = func.timezone("UTC", column)
            return func.date_trunc("hour", utc) + func.floor(
                func.extract("minute", utc) / SLOT_MINUTES
            ) * literal_column(f"interval '{SLOT_MINUTES} minutes'")
        minutes = cast(func.strftime("%M", column), Integer)
        return func.strftime("%Y-%m-%d %H:", column).concat(
            func.printf("%02d:00", minutes / SLOT_MINUTES * SLOT_MINUTES)
        )

    async def get_breakdown(
        self,
        project: Project,
        period: Period,
        filters: Filters,
        table: BreakdownTable,
        search: str = "",
        page: int = 1,
    ) -> Breakdown:
        """One of the report's tables in full: a page of BREAKDOWN_PAGE rows
        whose value contains `search`, the most frequent first, each with
        its count over the period before; and the total of all its rows."""
        skipped = (page - 1) * BREAKDOWN_PAGE
        if table == "campaigns":  # named in Python, from the query strings
            counts = await self._campaign_counts(project, period, filters)
            before = await self._campaign_counts(project, period.previous, filters)
            matching: list[dict[str, Any]] = [
                {"value": value, "count": count, "previous": before[value]}
                for value, count in _most_frequent(counts)
                if search.casefold() in value.casefold()
            ]
            return Breakdown(
                matching[skipped : skipped + BREAKDOWN_PAGE],
                counts.total(),
                len(matching) > skipped + BREAKDOWN_PAGE,
            )

        grouped = self._counts(table, project, period, filters).subquery()
        total = await self._scalar(select(func.coalesce(func.sum(grouped.c.count), 0)))
        stmt = select(grouped.c.value, grouped.c.count)
        if search:
            stmt = stmt.where(grouped.c.value.icontains(search, autoescape=True))
        result = await self.session.execute(
            stmt.order_by(grouped.c.count.desc(), grouped.c.value)
            .offset(skipped)
            .limit(BREAKDOWN_PAGE + 1)  # one more says whether there are more
        )
        rows: list[dict[str, Any]] = [dict(row._mapping) for row in result]
        more = len(rows) > BREAKDOWN_PAGE
        rows = rows[:BREAKDOWN_PAGE]
        grouped_before = self._counts(
            table, project, period.previous, filters
        ).subquery()
        previous = dict(
            (
                await self.session.execute(
                    select(grouped_before.c.value, grouped_before.c.count).where(
                        grouped_before.c.value.in_([row["value"] for row in rows])
                    )
                )
            )
            .tuples()
            .all()
        )
        for row in rows:
            row["previous"] = previous.get(row["value"], 0)
        return Breakdown(rows, total, more)

    def _counts(
        self, table: BreakdownTable, project: Project, period: Period, filters: Filters
    ) -> Select[Any]:
        """A report table's counts per value, unsorted. Campaigns are named
        in Python (_campaign_counts)."""
        if table in EVENT_COLUMNS:
            return self._event_counts(EVENT_COLUMNS[table], project, period, filters)
        if table in VISIT_COLUMNS:
            return self._visit_counts(VISIT_COLUMNS[table], project, period, filters)
        if table == "entry-pages":
            return self._entry_counts(project, period, filters)
        raise ValueError(table)

    def _event_counts(
        self, column: Any, project: Project, period: Period, filters: Filters
    ) -> Select[Any]:
        """Page views per value of `column`, those without one left out
        (page views with no referrer)."""
        stmt = self._events(
            select(column.label("value"), func.count(Event.id).label("count")),
            period,
            project,
            filters,
        )
        if column.class_ is Site:
            stmt = stmt.join(Site, Site.id == Event.site_id)
        return stmt.where(column != "").group_by(column)

    def _first_pageviews(
        self, project: Project, period: Period, filters: Filters
    ) -> Any:
        """Each counted visit's first page view (its path and query), over
        the visits the filters keep: with a page filter, where the visits
        that saw that page began."""
        visits = self._visits(select(Visit.id), period, project, filters)
        ranked = (
            select(
                Event.path,
                Event.query,
                func.row_number()
                .over(
                    partition_by=Event.visit_id,
                    order_by=(Event.occurred_at, Event.id),
                )
                .label("rank"),
            )
            .where(Event.visit_id.in_(visits))
            .where(Event.type == EventType.PAGEVIEW)
            .subquery()
        )
        return select(ranked).where(ranked.c.rank == 1).subquery()

    def _entry_counts(
        self, project: Project, period: Period, filters: Filters
    ) -> Select[Any]:
        """The page each counted visit started on."""
        first = self._first_pageviews(project, period, filters)
        return select(
            first.c.path.label("value"), func.count().label("count")
        ).group_by(first.c.path)

    async def _campaign_counts(
        self, project: Project, period: Period, filters: Filters
    ) -> Counter[str]:
        """Visits by the campaign their first page's UTM parameters name:
        the campaign, with its source; or the source alone."""
        first = self._first_pageviews(project, period, filters)
        rows = await self.session.execute(
            select(first.c.query, func.count())
            .where(first.c.query.contains("utm_"))
            .group_by(first.c.query)
        )
        counts: Counter[str] = Counter()
        for query, count in rows.tuples():
            if name := campaign_name(query):
                counts[name] += count
        return counts

    def _custom_events_of_visits(
        self, stmt: Select[Any], project: Project, period: Period, filters: Filters
    ) -> Select[Any]:
        """Custom events sent during the visits the report counts. Bounded
        in time too (a visit lasts at most MAX_VISIT_LENGTH): without it,
        the database reads the project's whole history (0.6 s on 300k
        events) rather than the period's.

        ponytail: found among the period's page views; an index on (project,
        type, time) when a project sends many custom events.
        """
        visits = self._visits(select(Visit.id), period, project, filters)
        return stmt.where(
            Event.project_id == project.id,
            Event.type == EventType.CUSTOM,
            Event.occurred_at >= period.start,
            Event.occurred_at < period.end + MAX_VISIT_LENGTH,
            Event.visit_id.in_(visits),
        )

    async def _custom_events(
        self, project: Project, period: Period, filters: Filters
    ) -> list[dict[str, Any]]:
        """Custom events by name: how many were sent, in how many visits."""
        stmt = self._custom_events_of_visits(
            select(
                Event.name.label("value"),
                func.count(Event.id).label("count"),
                func.count(distinct(Event.visit_id)).label("visits"),
            ),
            project,
            period,
            filters,
        )
        return await self._top(stmt.group_by(Event.name))

    async def _event_properties(
        self, project: Project, period: Period, filters: Filters
    ) -> list[dict[str, Any]]:
        """The properties of the filtered event: for each key, its values
        and how often each was sent, the most frequent first."""
        # ponytail: counted in Python, as JSON is queried differently by
        # each dialect; fine for thousands of events, an SQL path past that.
        rows = await self.session.scalars(
            self._custom_events_of_visits(
                select(Event.properties), project, period, filters
            ).where(Event.name == filters.event)
        )
        by_key: dict[str, Counter[str]] = {}
        for properties in rows:
            for key, value in properties.items():
                by_key.setdefault(key, Counter())[str(value)] += 1
        return [
            {
                "key": key,
                "rows": [
                    {"value": value, "count": count}
                    for value, count in sorted(
                        counts.items(), key=lambda kv: (-kv[1], kv[0])
                    )[:RESULTS_LIMIT]
                ],
            }
            for key, counts in sorted(by_key.items())
        ]

    def _visit_counts(
        self, column: Any, project: Project, period: Period, filters: Filters
    ) -> Select[Any]:
        return self._visits(
            select(column.label("value"), func.count(Visit.id).label("count")),
            period,
            project,
            filters,
        ).group_by(column)

    async def _top(self, stmt: Select[Any]) -> list[dict[str, Any]]:
        # Tie-break on the value so the order is stable.
        stmt = stmt.order_by(func.count().desc(), "value").limit(RESULTS_LIMIT)
        return [dict(row._mapping) for row in await self.session.execute(stmt)]

    async def _chart(
        self, project: Project, period: Period, tz: ZoneInfo, filters: Filters
    ) -> dict[str, Any]:
        """Visits and page views per local hour or day, zeros included."""
        visit_slot = self._utc_slot(Visit.started_at)
        visits = await self._per_slot(
            self._visits(
                select(visit_slot, func.count(Visit.id)), period, project, filters
            ).group_by(visit_slot)
        )
        event_slot = self._utc_slot(Event.occurred_at)
        pageviews = await self._per_slot(
            self._events(
                select(event_slot, func.count(Event.id)), period, project, filters
            ).group_by(event_slot)
        )

        buckets = time_buckets(period, tz)
        by_bucket_visits = regroup(visits, tz, period.unit)
        by_bucket_pageviews = regroup(pageviews, tz, period.unit)
        return {
            "granularity": period.unit,
            # Hours are UTC instants, shown in local time.
            "labels": [
                (b.astimezone(tz) if isinstance(b, datetime) else b).isoformat()
                for b in buckets
            ],
            "visits": [by_bucket_visits.get(bucket, 0) for bucket in buckets],
            "pageviews": [by_bucket_pageviews.get(bucket, 0) for bucket in buckets],
        }

    async def _per_slot(self, stmt: Select[Any]) -> dict[datetime, int]:
        result = await self.session.execute(stmt)
        return {_as_utc(slot): count for slot, count in result.tuples()}


def _most_frequent(counts: Counter[str]) -> list[tuple[str, int]]:
    """The most frequent first; ties by value, so the order is stable."""
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))


def campaign_name(query: str) -> str:
    """A campaign as a report names it, from a page's query string:
    "spring (newsletter)" for a campaign and its source, "newsletter" for a
    source alone; empty without UTM parameters."""
    params = parse_qs(query)
    campaign = params.get("utm_campaign", [""])[0].strip()
    source = params.get("utm_source", [""])[0].strip()
    if campaign and source:
        return f"{campaign} ({source})"
    return campaign or source


def _pct(part: int, whole: int) -> float | None:
    return part * 100 / whole if whole else None


def _as_utc(value: datetime | str) -> datetime:
    """Normalise a timestamp or a truncated hour: a string on SQLite, naive
    on PostgreSQL."""
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value.replace(tzinfo=UTC)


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
