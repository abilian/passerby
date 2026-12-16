"""Report figures for a project, computed from raw visits and events.

Excluded visits (bots, datacenters…) and their events are left out of
every figure, except the filtering report.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from statistics import quantiles
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import parse_qs
from zoneinfo import ZoneInfo

from sqlalchemy import (
    Float,
    Integer,
    Select,
    and_,
    case,
    cast,
    distinct,
    exists,
    func,
    literal_column,
    or_,
    select,
)

from passerby.projects.models import Project, Site
from passerby.reporting.filters import (
    BROWSER_VERSION,
    NO_FILTERS,
    OS_VERSION,
    Filters,
    page_matches,
)
from passerby.reporting.models import Annotation, Funnel, Goal, GoalKind
from passerby.reporting.periods import (
    Compare,
    Period,
    bucket_labels,
    chart_position,
    regroup,
    time_buckets,
)
from passerby.tracking.models import Event, EventType, Visit

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession

UTC_ZONE = ZoneInfo("UTC")
RESULTS_LIMIT = 10
# The places that sent people to an address not found, listed with it.
SOURCES = 3
# Rows on a page of a table's details.
BREAKDOWN_PAGE = 100
# The report's tables that have a page of details.
BreakdownTable = Literal[
    "pages",
    "entry-pages",
    "exit-pages",
    "referrers",
    "campaigns",
    # The UTM parameters campaigns leave out (CAMPAIGN_TABLES).
    "mediums",
    "terms",
    "contents",
    "sites",
    "countries",
    "browsers",
    "systems",
    "devices",
    "browser-versions",
    "system-versions",
    "screens",
    "languages",
    # The pages, with how their views went (get_engagement).
    "engagement",
]
SECONDS_PER_DAY = 86400.0
ONLINE_WINDOW = timedelta(minutes=5)
DAY, WEEK = timedelta(days=1), timedelta(days=7)
# The weeks a usual range is taken from (get_usual), and how many of them
# must have had visits.
USUAL_WEEKS, USUAL_MIN_WEEKS = 4, 2
# What the live page counts: the visits and page views of this long ago.
LIVE_WINDOW = timedelta(minutes=30)
# The visits the live page lists, the most recent first.
LIVE_VISITS = 20
# A visit's page views happen within this long of its start (the daily salt
# ends native visits at midnight UTC). Bounds the filters' subqueries.
MAX_VISIT_LENGTH = timedelta(days=1)
# Counts are made per slot of this length, in UTC: every timezone's offset
# is a whole number of them, so local days are exact.
SLOT_MINUTES = 15
# A consent-exempt project shows no figure about fewer visits than this: no
# table row, no filtered report, no goal, no comparison. No combination of
# criteria then singles out a visitor, as the CNIL's exemption asks.
MIN_VISITS = 10
# A page's time counts up to this long: past it, the tab was left open.
MAX_TIME_ON_PAGE = timedelta(minutes=30)
# Google's thresholds for the Core Web Vitals (web.dev/articles/vitals), at
# the 75th percentile: good up to the first, poor beyond the second.
VITALS = {"lcp_ms": (2500, 4000), "inp_ms": (200, 500), "cls": (0.1, 0.25)}


@dataclass(frozen=True)
class Breakdown:
    """A page of one of the report's tables, in full: rows of {value,
    count, previous}, the total of all the table's rows (None when a
    consent-exempt project holds it back: filtered, fewer than MIN_VISITS
    visits), and whether more rows follow."""

    rows: list[dict[str, Any]]
    total: int | None
    more: bool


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

    # The compared period's figures; None when there is none.
    compare: Headline | None = None
    # A consent-exempt project's filtered report, under MIN_VISITS visits in
    # the period or the one before: nothing else is filled in. Its other
    # filtered reports have no chart.
    held_back: bool = False
    # None when a consent-exempt project holds it back (see Live).
    currently_online: int | None = 0
    excluded: int = 0
    pages: Table = field(default_factory=list)
    # How the views of `pages` went, by page.
    engagement: dict[str, Engagement] = field(default_factory=dict)
    not_found: list[NotFound] = field(default_factory=list)
    funnels: list[FunnelReport] = field(default_factory=list)
    entry_pages: Table = field(default_factory=list)
    exit_pages: Table = field(default_factory=list)
    campaigns: Table = field(default_factory=list)
    referrers: Table = field(default_factory=list)
    referrer_urls: Table = field(default_factory=list)
    hostnames: Table = field(default_factory=list)
    countries: Table = field(default_factory=list)
    # Every country's visits, by ISO code ("" for unknown), for the map.
    country_visits: dict[str, int] = field(default_factory=dict)
    browsers: Table = field(default_factory=list)
    operating_systems: Table = field(default_factory=list)
    device_types: Table = field(default_factory=list)
    browser_versions: Table = field(default_factory=list)
    system_versions: Table = field(default_factory=list)
    screens: Table = field(default_factory=list)
    languages: Table = field(default_factory=list)
    # The campaigns' other UTM parameters, by name (CAMPAIGN_TABLES).
    utm: dict[str, Table] = field(default_factory=dict)
    events: Table = field(default_factory=list)
    # One {"goal", "visits", "previous", "rate", "previous_rate"} per goal.
    goals: list[dict[str, Any]] = field(default_factory=list)
    # One {"key", "rows"} per property of the event filtered on.
    event_properties: list[dict[str, Any]] = field(default_factory=list)
    # The period's notes, oldest first: {"id", "at", "text", "x"}, x being
    # where the chart marks it, from 0 to 1.
    annotations: list[dict[str, Any]] = field(default_factory=list)
    chart: dict[str, Any] = field(default_factory=dict)
    chart_previous: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Engagement:
    """How a page's views went: the median time on the page (seconds) and
    scroll depth (%), and the 75th percentile of each Core Web Vital and of
    the load time (ms). None where no view measured it, or, in a
    consent-exempt project, fewer than MIN_VISITS visits did."""

    time: float | None = None
    scroll: float | None = None
    lcp_ms: float | None = None
    inp_ms: float | None = None
    cls: float | None = None
    load_time: float | None = None

    def tone(self, vital: str) -> Literal["success", "warning", "danger"]:
        """A vital's tone by Google's thresholds (VITALS); call it on a
        vital that has a value."""
        good, poor = VITALS[vital]
        value = getattr(self, vital)
        if value <= good:
            return "success"
        return "warning" if value <= poor else "danger"


@dataclass(frozen=True)
class NotFound:
    """An address marked not found: its views, and where the most of them
    came from (`sources`, with their views): the page before in the visit,
    for a link of the site, or the referrer, for another's."""

    path: str
    views: int
    sources: list[tuple[str, int]]


@dataclass(frozen=True)
class FunnelReport:
    """How far the period's visits went through a funnel: for each step,
    the visits that took it and every step before, in order; None from
    the first held back (fewer than MIN_VISITS, consent-exempt)."""

    funnel: Funnel
    visits: list[int | None]


@dataclass(frozen=True)
class Step:
    """A place a page's views came from, or went to: another page; for an
    entry, the referrer (empty: direct); or, for an exit, the visit's end."""

    kind: Literal["page", "entry", "exit"]
    value: str
    views: int


@dataclass(frozen=True)
class Flow:
    """Where a page's views came from and went to (get_flow): the
    RESULTS_LIMIT most frequent of each, out of `views`; None when a
    consent-exempt project holds them back (fewer than MIN_VISITS visits)."""

    views: int | None
    came_from: list[Step]
    went_to: list[Step]


@dataclass(frozen=True)
class Live:
    """A project's last LIVE_WINDOW (get_live): who is online now, the
    visits and page views, the top pages, referrers and countries; and,
    when asked, the latest visits with their paths. Counts are None when
    a consent-exempt project holds them back (fewer than MIN_VISITS)."""

    online: int | None
    visits: int | None
    pageviews: int | None
    pages: Table
    referrers: Table
    countries: Table
    recent: list[Visit] = field(default_factory=list)
    paths: dict[UUID, dict[str, Any]] = field(default_factory=dict)


# A site, by its project's id and its hostname.
type SiteKey = tuple[UUID, str]


@dataclass(frozen=True)
class SiteShare(Summary):
    """A site's part of its project's traffic: the figures of the visits
    with a page view on it, in the period, their number per hour, day or
    month (Period.unit), and the same in the period compared. A
    consent-exempt project lists no site of fewer than MIN_VISITS visits,
    holds back such a period compared (None), and draws no site's trend:
    an hour of it could hold a single visit."""

    hostname: str = ""
    prev_visits: int | None = 0
    spark: tuple[int, ...] = ()
    spark_previous: tuple[int, ...] = ()


@dataclass(frozen=True)
class Overview(Summary):
    """What the overview shows of a project, besides its headline figures:
    those of the period compared (Period.compared; the period before when
    nothing is), the visits left out of both, who is online, when it was
    last visited, the network most of its left-out visits came from, its
    addresses not found, its visits per hour, day or month (Period.unit) of
    both periods, its sites, and its conversions."""

    previous: Summary = Summary()
    excluded: int = 0
    prev_excluded: int = 0
    online: int | None = 0  # None: held back, as Live's
    last_seen: datetime | None = None
    top_excluded_network: tuple[int, str, int] | None = None
    # The addresses marked not found most viewed in the period, with their
    # views (at most RESULTS_LIMIT).
    not_found: tuple[tuple[str, int], ...] = ()
    spark: tuple[int, ...] = ()
    spark_previous: tuple[int, ...] = ()
    sites: tuple[SiteShare, ...] = ()
    # The counted visits that reached one of its goals; None without a goal,
    # or held back.
    conversions: int | None = None
    # Counted visits in the last DAY, and in the WEEK before it, whatever
    # the period: what a spike is judged on.
    last_day: int = 0
    week_before: int = 0


# What the report's tables count: page views per value of a page view's
# column, or visits per value of a visit's.
EVENT_COLUMNS: dict[str, Any] = {
    "pages": Event.path,
    "engagement": Event.path,
    "referrers": Event.referrer_host,
    "sites": Site.hostname,
}
# What a page view measures, besides its time (get_engagement).
MEASURES = ("scroll", "lcp_ms", "inp_ms", "cls", "load_time")
VISIT_COLUMNS: dict[str, Any] = {
    # The visit's first and last page views: with a page filter, where the
    # visits that saw that page began, and ended.
    "entry-pages": Visit.entry_path,
    "exit-pages": Visit.exit_path,
    "countries": Visit.country,
    "browsers": Visit.browser,
    "systems": Visit.os,
    "devices": Visit.device_type,
    "browser-versions": BROWSER_VERSION,
    "system-versions": OS_VERSION,
    "screens": Visit.screen,
    "languages": Visit.language,
}
# The visit tables of what the tracker sent from 0.5 on: earlier visits,
# which have none, are left out rather than shown as "Unknown".
RECORDED: dict[str, Any] = {
    "browser-versions": Visit.browser_version != "",
    "system-versions": Visit.os_version != "",
    "screens": Visit.screen != "",
    "languages": Visit.language != "",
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
        compare: Compare = "previous",
    ) -> Report:
        """Every figure of a project's report, and those of the period it
        is compared with (Period.compared), if any."""
        before = period.compared(compare)
        current, previous = await self._headlines(project, period, before, filters)
        if (
            project.consent_exempt
            and filters.active()
            and (
                current.visits < MIN_VISITS
                or (previous and self.shown(project, previous.visits) is None)
            )
        ):
            return Report(held_back=True)
        online = (await self._online([project.id])).get(project.id, 0)
        # Left out of every figure above, under the same filters.
        excluded = await self._scalar(
            self._visits(
                select(func.count(Visit.id)), period, project, filters, excluded=True
            )
        )
        # A consent-exempt project's filtered report has no chart: an hour of
        # it could hold a single visit.
        charted = not (project.consent_exempt and filters.active())

        async def top(table: BreakdownTable) -> list[dict[str, Any]]:
            return await self._top(self._counts(table, project, period, filters))

        pages = await top("pages")
        utm = {
            table: _most_frequent(counts)[:RESULTS_LIMIT]
            for table, counts in (
                await self._campaign_counts(project, period, filters)
            ).items()
        }
        # Every country, for the map; the table shows the first ones.
        countries: Table = [
            dict(row._mapping)
            for row in await self.session.execute(
                self._counts("countries", project, period, filters).order_by(
                    func.count().desc(), "value"
                )
            )
        ]
        return Report(
            **vars(current),
            compare=previous,
            currently_online=self.shown(project, online),
            excluded=excluded,
            pages=pages,
            engagement=await self.get_engagement(
                project, period, filters, [row["value"] for row in pages]
            ),
            not_found=await self.get_not_found(project, period, filters),
            funnels=await self.get_funnels(project, period, filters),
            entry_pages=await top("entry-pages"),
            exit_pages=await top("exit-pages"),
            campaigns=[
                {"value": name, "count": count} for name, count in utm["campaigns"]
            ],
            utm={
                table: [{"value": name, "count": count} for name, count in rows]
                for table, rows in utm.items()
                if table != "campaigns"
            },
            referrers=await top("referrers"),
            referrer_urls=await self._top(
                self._event_counts(Event.referrer, project, period, filters)
            )
            if filters.referrer and not project.consent_exempt
            else [],
            hostnames=await top("sites"),
            countries=countries[:RESULTS_LIMIT],
            country_visits={row["value"]: row["count"] for row in countries},
            browsers=await top("browsers"),
            operating_systems=await top("systems"),
            device_types=await top("devices"),
            browser_versions=await top("browser-versions"),
            system_versions=await top("system-versions"),
            screens=await top("screens"),
            languages=await top("languages"),
            events=await self._custom_events(project, period, filters),
            goals=await self._goals(
                project, period, before, filters, current, previous
            ),
            event_properties=await self._event_properties(project, period, filters)
            if filters.event
            else [],
            annotations=await self._annotations(project, period, tz),
            chart=await self._chart(project, period, tz, filters) if charted else {},
            # The compared period's, drawn under this period's as a ghost line.
            chart_previous=await self._chart(project, before, tz, filters)
            if charted and before
            else {},
        )

    async def get_live(self, project: Project, *, with_visits: bool) -> Live:
        """The project's last LIVE_WINDOW (see Live): its latest visits
        only `with_visits`, which a consent-exempt project never lists."""
        period = Period(self.now - LIVE_WINDOW, self.now)
        visits = await self._scalar(
            self._visits(select(func.count(Visit.id)), period, project)
        )
        pageviews = await self._scalar(
            self._events(select(func.count(Event.id)), period, project)
        )
        online = (await self._online([project.id])).get(project.id, 0)
        recent: list[Visit] = []
        if with_visits and not project.consent_exempt:
            recent = list(
                await self.session.scalars(
                    self._visits(select(Visit), period, project)
                    .order_by(Visit.started_at.desc())
                    .limit(LIVE_VISITS)
                )
            )

        async def top(table: BreakdownTable) -> Table:
            return await self._top(self._counts(table, project, period, NO_FILTERS))

        # Few visits are about few people: held back under MIN_VISITS, as a
        # table row is (a zero is about nobody).
        def shown(count: int) -> int | None:
            return self.shown(project, count)

        return Live(
            online=shown(online),
            visits=shown(visits),
            pageviews=pageviews if shown(visits) is not None else None,
            pages=await top("pages"),
            referrers=await top("referrers"),
            countries=await top("countries"),
            recent=recent,
            paths=await self.get_visit_paths([visit.id for visit in recent]),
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
        self,
        projects: Sequence[Project],
        period: Period,
        tz: ZoneInfo,
        compare: Compare = "previous",
    ) -> dict[UUID, Overview]:
        """What the overview shows of each project (see Overview)."""
        if not projects:
            return {}
        ids = [project.id for project in projects]
        by_id = {project.id: project for project in projects}
        before = period.compared(compare) or period.previous
        current = await self.get_summaries(projects, period)
        previous = await self.get_summaries(projects, before)
        excluded = await self._excluded(ids, period)
        prev_excluded = await self._excluded(ids, before)
        online = await self._online(ids)
        spark = await self._series(ids, period, tz)
        spark_previous = await self._series(ids, before, tz)
        sites = await self._sites(ids, period, before, tz)
        last_seen = await self._last_seen(ids)
        top_network = await self._top_excluded_networks(ids, period)
        not_found = await self._not_found_counts(ids, period)
        last_day = await self._last_day(ids)
        conversions = await self._conversions(ids, period)
        return {
            pid: Overview(
                **vars(current[pid]),
                previous=previous[pid],
                excluded=excluded.get(pid, 0),
                prev_excluded=prev_excluded.get(pid, 0),
                online=self.shown(by_id[pid], online.get(pid, 0)),
                last_seen=last_seen.get(pid),
                top_excluded_network=top_network.get(pid),
                not_found=tuple(not_found[pid][:RESULTS_LIMIT]),
                spark=spark[pid],
                spark_previous=spark_previous[pid],
                sites=self._shown_sites(by_id[pid], sites[pid]),
                last_day=last_day.get(pid, (0, 0))[0],
                week_before=last_day.get(pid, (0, 0))[1],
                conversions=self.shown(by_id[pid], conversions[pid])
                if pid in conversions
                else None,
            )
            for pid in ids
        }

    async def get_usual(
        self, projects: Sequence[Project], period: Period, tz: ZoneInfo
    ) -> list[tuple[int, int]]:
        """The usual range of the projects' visits together, per hour or day
        of the period: the fewest and the most at the same hour or day of
        the USUAL_WEEKS weeks before, those without a visit left out (not
        tracked yet). Empty when counted per month, or with fewer than
        USUAL_MIN_WEEKS weeks of visits."""
        if period.unit == "month":
            return []
        ids = [project.id for project in projects]
        weeks = []
        for back in range(1, USUAL_WEEKS + 1):
            shift = back * WEEK
            series = await self._series(
                ids, Period(period.start - shift, period.end - shift), tz
            )
            week = [sum(counts) for counts in zip(*series.values(), strict=True)]
            if any(week):
                weeks.append(week)
        if len(weeks) < USUAL_MIN_WEEKS:
            return []
        return [(min(counts), max(counts)) for counts in zip(*weeks, strict=False)]

    async def _last_day(self, ids: list[UUID]) -> dict[UUID, tuple[int, int]]:
        """Each project's counted visits in the last DAY, and in the WEEK
        before it, in one pass."""
        day = Period(self.now - DAY, self.now)
        today = Visit.started_at >= day.start
        rows = await self.session.execute(
            self._visits(
                select(
                    Visit.project_id,
                    func.count(case((today, Visit.id))),
                    func.count(case((~today, Visit.id))),
                ),
                Period(day.start - WEEK, self.now),
            )
            .where(Visit.project_id.in_(ids))
            .group_by(Visit.project_id)
        )
        return {pid: (n, before) for pid, n, before in rows.tuples()}

    def _shown_sites(
        self, project: Project, sites: tuple[SiteShare, ...]
    ) -> tuple[SiteShare, ...]:
        """A project's sites as a consent-exempt project shows them."""
        if not project.consent_exempt:
            return sites
        return tuple(
            replace(
                site,
                prev_visits=self.shown(project, site.prev_visits or 0),
                spark=(),
                spark_previous=(),
            )
            for site in sites
            if self.shown(project, site.visits) is not None
        )

    async def _excluded(self, ids: list[UUID], period: Period) -> dict[UUID, int]:
        """Each project's visits left out in the period."""
        rows = await self.session.execute(
            self._visits(
                select(Visit.project_id, func.count(Visit.id)), period, excluded=True
            )
            .where(Visit.project_id.in_(ids))
            .group_by(Visit.project_id)
        )
        return dict(rows.tuples().all())

    async def get_combined(
        self, projects: Sequence[Project], period: Period
    ) -> dict[str, Table]:
        """The projects' top pages (named with their site's hostname),
        referrers and countries together, as the overview shows them: page
        views, and visits for countries. A consent-exempt project's rows of
        fewer than MIN_VISITS visits are left out, as on its report."""
        ids = [project.id for project in projects]
        exempt = [project.id for project in projects if project.consent_exempt]

        async def top(stmt: Select[Any], project: Any, visits: Any) -> Table:
            if exempt:
                stmt = stmt.having(or_(project.not_in(exempt), visits >= MIN_VISITS))
            each = stmt.subquery()
            rows = await self.session.execute(
                select(each.c.value, func.sum(each.c.count).label("count"))
                .group_by(each.c.value)
                .order_by(func.sum(each.c.count).desc(), each.c.value)
                .limit(RESULTS_LIMIT)
            )
            return [{"value": value, "count": count} for value, count in rows.tuples()]

        def views(value: Any) -> Select[Any]:
            return (
                self._events(
                    select(value.label("value"), func.count(Event.id).label("count")),
                    period,
                )
                .where(Event.project_id.in_(ids))
                .group_by(Event.project_id, value)
            )

        page = Site.hostname + Event.path
        visits = func.count(distinct(Event.visit_id))
        return {
            "pages": await top(
                views(page).join(Site, Site.id == Event.site_id),
                Event.project_id,
                visits,
            ),
            "referrers": await top(
                views(Event.referrer_host).where(Event.referrer_host != ""),
                Event.project_id,
                visits,
            ),
            "countries": await top(
                self._visits(
                    select(
                        Visit.country.label("value"),
                        func.count(Visit.id).label("count"),
                    ),
                    period,
                )
                .where(Visit.project_id.in_(ids), Visit.country.is_not(None))
                .group_by(Visit.project_id, Visit.country),
                Visit.project_id,
                func.count(Visit.id),
            ),
        }

    async def _conversions(self, ids: list[UUID], period: Period) -> dict[UUID, int]:
        """The counted visits in the period that reached one of their
        project's goals, for each project with a goal."""
        goals = list(
            await self.session.scalars(select(Goal).where(Goal.project_id.in_(ids)))
        )
        if not goals:
            return {}
        reached = exists().where(
            Event.visit_id == Visit.id,
            or_(*(and_(Event.project_id == g.project_id, reaches(g)) for g in goals)),
        )
        rows = await self.session.execute(
            self._visits(select(Visit.project_id, func.count(Visit.id)), period)
            .where(Visit.project_id.in_(ids), reached)
            .group_by(Visit.project_id)
        )
        return {goal.project_id: 0 for goal in goals} | dict(rows.tuples().all())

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

    async def _series(
        self, ids: list[UUID], period: Period, tz: ZoneInfo
    ) -> dict[UUID, tuple[int, ...]]:
        """Each project's visits per hour, day or month of the period
        (Period.unit), zeros included."""
        slot = self._utc_slot(Visit.started_at)
        rows = await self.session.execute(
            self._visits(select(Visit.project_id, slot, func.count(Visit.id)), period)
            .where(Visit.project_id.in_(ids))
            .group_by(Visit.project_id, slot)
        )
        slots: dict[UUID, dict[datetime, int]] = {pid: {} for pid in ids}
        for pid, utc_slot, count in rows.tuples():
            slots[pid][_as_utc(utc_slot)] = count
        buckets = time_buckets(period, tz)
        series = {}
        for pid in ids:
            counts = regroup(slots[pid], tz, period.unit)
            series[pid] = tuple(counts.get(bucket, 0) for bucket in buckets)
        return series

    async def _sites(
        self, ids: list[UUID], period: Period, before: Period, tz: ZoneInfo
    ) -> dict[UUID, tuple[SiteShare, ...]]:
        """Each project's sites, the busiest first."""
        now = await self._site_figures(ids, period, tz)
        then = await self._site_figures(ids, before, tz)
        nothing = (Summary(), (0,) * len(time_buckets(period, tz)))
        nothing_before = (Summary(), (0,) * len(time_buckets(before, tz)))
        sites: dict[UUID, list[SiteShare]] = {pid: [] for pid in ids}
        for pid, hostname in now.keys() | then.keys():
            figures, spark = now.get((pid, hostname), nothing)
            prev, spark_previous = then.get((pid, hostname), nothing_before)
            sites[pid].append(
                SiteShare(
                    **vars(figures),
                    hostname=hostname,
                    prev_visits=prev.visits,
                    spark=spark,
                    spark_previous=spark_previous,
                )
            )
        return {
            pid: tuple(sorted(found, key=lambda site: (-site.visits, site.hostname)))
            for pid, found in sites.items()
        }

    async def _site_figures(
        self, ids: list[UUID], period: Period, tz: ZoneInfo
    ) -> dict[SiteKey, tuple[Summary, tuple[int, ...]]]:
        """Each site's figures in the period, by project and hostname: those
        of the visits with a page view on it, and their number per hour, day
        or month."""
        seen = (
            self._events(
                select(Event.project_id, Event.site_id, Event.visit_id), period
            )
            .where(Event.project_id.in_(ids))
            .distinct()
            .subquery()
        )
        slot = self._utc_slot(Visit.started_at)
        rows = await self.session.execute(
            select(
                seen.c.project_id,
                Site.hostname,
                slot,
                func.count(Visit.id),
                func.sum(case((Visit.is_bounce, 1), else_=0)),
                func.sum(self._duration_seconds()),
            )
            .join(Visit, Visit.id == seen.c.visit_id)
            .join(Site, Site.id == seen.c.site_id)
            .group_by(seen.c.project_id, Site.hostname, slot)
        )
        visits: Counter[SiteKey] = Counter()
        bounces: Counter[SiteKey] = Counter()
        seconds: dict[SiteKey, float] = defaultdict(float)
        slots: dict[SiteKey, dict[datetime, int]] = defaultdict(dict)
        for pid, hostname, utc_slot, count, bounced, lasted in rows.tuples():
            key = (pid, hostname)
            visits[key] += count
            bounces[key] += bounced or 0
            seconds[key] += lasted or 0
            slots[key][_as_utc(utc_slot)] = count
        pageviews = await self.session.execute(
            self._events(
                select(Event.project_id, Site.hostname, func.count(Event.id)), period
            )
            .join(Site, Site.id == Event.site_id)
            .where(Event.project_id.in_(ids))
            .group_by(Event.project_id, Site.hostname)
        )
        views = {(pid, hostname): n for pid, hostname, n in pageviews.tuples()}
        buckets = time_buckets(period, tz)
        figures = {}
        for key, count in visits.items():
            counts = regroup(slots[key], tz, period.unit)
            figures[key] = (
                summarize(count, bounces[key], seconds[key] / count, views.get(key, 0)),
                tuple(counts.get(bucket, 0) for bucket in buckets),
            )
        return figures

    async def _last_seen(self, ids: list[UUID]) -> dict[UUID, datetime]:
        """When each project was last visited, whatever the period: a tracker
        gone silent shows here first. Its latest visit, read backwards along
        ix_visit_project_last_seen: a max() would read all of them."""
        latest = (
            select(Visit.last_seen_at)
            .where(Visit.project_id == Project.id, Visit.excluded_reason.is_(None))
            .order_by(Visit.last_seen_at.desc())
            .limit(1)
            .scalar_subquery()
        )
        rows = await self.session.execute(
            select(Project.id, latest).where(Project.id.in_(ids))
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
            assert asn is not None  # filtered out above; the column's type allows it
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
        self, project: Project, period: Period, before: Period | None, filters: Filters
    ) -> tuple[Headline, Headline | None]:
        """Headline figures for the period and the one compared, if any.

        One pass over each table covers both periods: aggregates are split
        by period with CASE, rather than running every query twice. The
        periods may be apart (a year earlier), or overlap (a year earlier,
        for a range of years): each row counts in each period it falls in.
        """
        compared = before or period
        both = Period(min(compared.start, period.start), period.end)
        duration = self._duration_seconds()

        def visit_figures(within: Period) -> list[Any]:
            now = (Visit.started_at >= within.start) & (Visit.started_at < within.end)
            return [
                func.count(case((now, Visit.id))),
                func.sum(case((now & Visit.is_bounce, 1), else_=0)),
                func.avg(case((now, duration))),
            ]

        def event_figures(within: Period) -> list[Any]:
            now = (Event.occurred_at >= within.start) & (Event.occurred_at < within.end)
            return [
                func.count(case((now, Event.id))),
                func.avg(case((now, Event.load_time))),
            ]

        # The gap between the periods, a year earlier, isn't read.
        gap_end = max(compared.end, period.start)
        visit_row = (
            await self.session.execute(
                self._visits(
                    select(*visit_figures(period), *visit_figures(compared)),
                    both,
                    project,
                    filters,
                ).where(
                    (Visit.started_at < compared.end) | (Visit.started_at >= gap_end)
                )
            )
        ).one()
        event_row = (
            await self.session.execute(
                self._events(
                    select(*event_figures(period), *event_figures(compared)),
                    both,
                    project,
                    filters,
                ).where(
                    (Event.occurred_at < compared.end) | (Event.occurred_at >= gap_end)
                )
            )
        ).one()

        def headline(visits: Any, events: Any) -> Headline:
            (count, bounces, duration), (views, load_time) = visits, events
            summary = summarize(count, bounces, duration, views)
            return Headline(**vars(summary), avg_load_time=load_time)

        return (
            headline(visit_row[:3], event_row[:2]),
            headline(visit_row[3:], event_row[2:]) if before else None,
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
        compare: Compare = "previous",
        *,
        every_row: bool = False,
    ) -> Breakdown:
        """One of the report's tables in full: a page of BREAKDOWN_PAGE rows
        (or `every_row`, for a CSV) whose value contains `search`, the most
        frequent first, each with its count over the compared period (None
        without one); and the total of all its rows."""
        per_page = None if every_row else BREAKDOWN_PAGE
        skipped = (page - 1) * (per_page or 0)
        end = skipped + per_page if per_page is not None else None
        compared = period.compared(compare)
        if table in CAMPAIGN_TABLES:  # named in Python, from the query strings
            counts = (await self._campaign_counts(project, period, filters))[table]
            before = (
                (await self._campaign_counts(project, compared, filters))[table]
                if compared
                else None
            )
            matching: list[dict[str, Any]] = [
                {
                    "value": value,
                    "count": count,
                    "previous": before[value] if before is not None else None,
                }
                for value, count in _most_frequent(counts)
                if search.casefold() in value.casefold()
            ]
            return Breakdown(
                matching[skipped:end],
                counts.total(),
                end is not None and len(matching) > end,
            )

        every = self._counts(table, project, period, filters, held_back=False)
        total: int | None = await self._scalar(
            # A sum of counts (bigint) is a decimal on PostgreSQL: a count.
            select(cast(func.coalesce(func.sum(every.subquery().c.count), 0), Integer))
        )
        if project.consent_exempt and filters.active():
            # Its rows are held back one by one; their total, as the report.
            visits = await self._scalar(
                self._visits(select(func.count(Visit.id)), period, project, filters)
            )
            if self.shown(project, visits) is None:
                total = None
        grouped = self._counts(table, project, period, filters).subquery()
        stmt = select(grouped.c.value, grouped.c.count)
        if search:
            stmt = stmt.where(grouped.c.value.icontains(search, autoescape=True))
        stmt = stmt.order_by(grouped.c.count.desc(), grouped.c.value)
        if per_page is not None:
            # One more says whether there are more.
            stmt = stmt.offset(skipped).limit(per_page + 1)
        result = await self.session.execute(stmt)
        rows: list[dict[str, Any]] = [dict(row._mapping) for row in result]
        more = per_page is not None and len(rows) > per_page
        rows = rows[:per_page]
        if compared is None:
            return Breakdown([row | {"previous": None} for row in rows], total, more)
        grouped_before = self._counts(
            table, project, compared, filters, held_back=False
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
            row["previous"] = self.shown(project, previous.get(row["value"], 0))
        return Breakdown(rows, total, more)

    async def get_engagement(
        self, project: Project, period: Period, filters: Filters, pages: list[str]
    ) -> dict[str, Engagement]:
        """How the period's views of each of `pages` went (Engagement). A
        view's time is from its page view to its last heartbeat, if it had
        one, up to MAX_TIME_ON_PAGE.

        ponytail: every view of the pages read, and the percentiles taken in
        Python (SQLite has none); ADR 001's rollups would keep a histogram
        per page for a busy site.
        """
        rows = await self.session.execute(
            self._events(
                select(
                    Event.path,
                    Event.visit_id,
                    Event.occurred_at,
                    Event.last_seen_at,
                    Event.scroll,
                    Event.lcp_ms,
                    Event.inp_ms,
                    Event.cls,
                    Event.load_time,
                ),
                period,
                project,
                filters,
            ).where(Event.path.in_(pages))
        )
        # For each page and measure, the views' values, with their visits.
        measured: defaultdict[str, defaultdict[str, list[tuple[UUID, float]]]] = (
            defaultdict(lambda: defaultdict(list))
        )
        for path, visit, start, end, *values in rows.tuples():
            seconds = (min(end - start, MAX_TIME_ON_PAGE)).total_seconds()
            named = zip(("time", *MEASURES), (seconds or None, *values), strict=True)
            for name, value in named:
                if value is not None:
                    measured[path][name].append((visit, value))

        def figure(values: list[tuple[UUID, float]], quartile: int) -> float | None:
            visits = len({visit for visit, _ in values})
            if not visits or (project.consent_exempt and visits < MIN_VISITS):
                return None
            numbers = [v for _, v in values]
            # One value is its own median and percentile: Python before 3.13
            # refuses quantiles of a single value. The inclusive method keeps
            # to the values seen.
            if len(numbers) == 1:
                return numbers[0]
            return quantiles(numbers, method="inclusive")[quartile]

        median, p75 = 1, 2
        return {
            path: Engagement(
                time=figure(by_name["time"], median),
                scroll=figure(by_name["scroll"], median),
                **{name: figure(by_name[name], p75) for name in MEASURES[1:]},
            )
            for path in pages
            for by_name in [measured[path]]
        }

    async def get_not_found(
        self, project: Project, period: Period, filters: Filters
    ) -> list[NotFound]:
        """The addresses marked not found most viewed in the period, each
        with the SOURCES places that sent the most views there. A consent-
        exempt project keeps referrers' sites alone, and holds back
        addresses and sources of fewer than MIN_VISITS visits.

        ponytail: the page before is found in Python, from the visits'
        page views; LAG() in SQL if a site has many not-found views.
        """
        counts = self._event_counts(Event.path, project, period, filters).where(
            Event.not_found.is_(True)
        )
        visits = func.count(distinct(Event.visit_id))
        top = await self._top(self._held_back(counts, project, visits))
        if not top:
            return []
        views = await self.session.execute(
            self._events(
                select(
                    Event.path,
                    Event.visit_id,
                    Event.occurred_at,
                    Event.referrer,
                    Event.referrer_host,
                ),
                period,
                project,
                filters,
            ).where(
                Event.not_found.is_(True), Event.path.in_([r["value"] for r in top])
            )
        )
        not_found = views.tuples().all()
        # Every page view of those visits, to find the one before each.
        earlier: defaultdict[UUID, list[tuple[datetime, str]]] = defaultdict(list)
        for visit, at, path in await self.session.execute(
            select(Event.visit_id, Event.occurred_at, Event.path).where(
                Event.visit_id.in_({view[1] for view in not_found}),
                Event.type == EventType.PAGEVIEW,
            )
        ):
            earlier[visit].append((at, path))
        # Per address and source, the views and their visits. A consent-
        # exempt project's page views have no referrer, only its site.
        views_from: Counter[tuple[str, str]] = Counter()
        visits_from: defaultdict[tuple[str, str], set[UUID]] = defaultdict(set)
        for path, visit, at, referrer, host in not_found:
            before = [view for view in earlier[visit] if view[0] < at]
            if source := max(before)[1] if before else referrer or host:
                views_from[path, source] += 1
                visits_from[path, source].add(visit)
        shown = [
            (key, count)
            for key, count in views_from.most_common()
            if self.shown(project, len(visits_from[key])) is not None
        ]
        return [
            NotFound(
                row["value"],
                row["count"],
                sorted(
                    (
                        (source, count)
                        for (path, source), count in shown
                        if path == row["value"]
                    ),
                    key=lambda pair: (-pair[1], pair[0]),
                )[:SOURCES],
            )
            for row in top
        ]

    async def get_funnels(
        self, project: Project, period: Period, filters: Filters
    ) -> list[FunnelReport]:
        """Each of the project's funnels, over the period's visits (see
        FunnelReport). The moments each visit reached each step are read,
        then each visit's steps are walked in order in Python.

        ponytail: reads every reaching event of the period; ADR 001's
        rollups would serve a busy site.
        """
        funnels = await self.session.scalars(
            select(Funnel).where(Funnel.project_id == project.id).order_by(Funnel.name)
        )
        visits = self._visits(select(Visit.id), period, project, filters)
        reports = []
        for funnel in funnels:
            # For each visit, the moments it reached each step.
            moments: dict[UUID, list[list[datetime]]] = {}
            for index, goal in enumerate(funnel.goals):
                rows = await self.session.execute(
                    select(Event.visit_id, Event.occurred_at).where(
                        Event.project_id == project.id,
                        Event.occurred_at >= period.start,
                        Event.occurred_at < period.end + MAX_VISIT_LENGTH,
                        Event.visit_id.in_(visits),
                        reaches(goal),
                    )
                )
                for visit, moment in rows.tuples():
                    steps = moments.setdefault(visit, [[] for _ in funnel.steps])
                    steps[index].append(moment)
            taken = Counter(took_in_order(reached) for reached in moments.values())
            counts: list[int | None] = [
                sum(n for steps, n in taken.items() if steps > index)
                for index in range(len(funnel.steps))
            ]
            if project.consent_exempt:
                first_held = next(
                    (i for i, n in enumerate(counts) if n and n < MIN_VISITS), None
                )
                if first_held is not None:
                    counts[first_held:] = [None] * (len(counts) - first_held)
            reports.append(FunnelReport(funnel, counts))
        return reports

    async def get_flow(
        self, project: Project, period: Period, filters: Filters
    ) -> Flow:
        """Where the period's views of the page filtered on (`filters.page`)
        came from: the page before in the visit, or for an entry, the
        visit's referrer; and where they went: the next page, or the
        visit's end. A consent-exempt project holds back the steps of fewer
        than MIN_VISITS visits.

        The page before and after come from LAG and LEAD over the visits'
        page views, read from a day around the period, so that a visit
        across its start or end keeps its order.
        """
        around = Period(period.start - MAX_VISIT_LENGTH, period.end + MAX_VISIT_LENGTH)
        # Every page view of the visits, the page-level filters left out:
        # they choose which views the flow is about, not their neighbours.
        visit_level = replace(filters, site="", page="", referrer="")
        order = (Event.occurred_at, Event.id)
        views = self._events(
            select(
                Event.id,
                Event.visit_id,
                func.lag(Event.path)
                .over(partition_by=Event.visit_id, order_by=order)
                .label("before"),
                func.lead(Event.path)
                .over(partition_by=Event.visit_id, order_by=order)
                .label("after"),
                case(
                    (Event.referrer != "", Event.referrer), else_=Event.referrer_host
                ).label("referrer"),
            ),
            around,
            project,
            visit_level,
        ).subquery()
        chosen = self._events(select(Event.id), period, project, filters)
        visits = func.count(distinct(views.c.visit_id))

        async def steps(*columns: Any) -> list[tuple[Any, ...]]:
            stmt = (
                select(*columns, func.count(), visits)
                .where(views.c.id.in_(chosen))
                .group_by(*columns)
            )
            return list((await self.session.execute(stmt)).tuples())

        # An entry's referrer; for the views after it, the page before alone.
        entry = case((views.c.before.is_(None), views.c.referrer))
        came = await steps(views.c.before, entry)
        went = await steps(views.c.after)
        came_from = [
            Step("entry", referrer, n) if before is None else Step("page", before, n)
            for before, referrer, n, v in came
            if self.shown(project, v) is not None
        ]
        went_to = [
            Step("exit", "", n) if after is None else Step("page", after, n)
            for after, n, v in went
            if self.shown(project, v) is not None
        ]

        def top(found: list[Step]) -> list[Step]:
            return sorted(found, key=lambda step: (-step.views, step.value))[
                :RESULTS_LIMIT
            ]

        if project.consent_exempt:
            chosen_visits = select(func.count(distinct(views.c.visit_id))).where(
                views.c.id.in_(chosen)
            )
            if self.shown(project, await self._scalar(chosen_visits)) is None:
                return Flow(None, [], [])
        return Flow(sum(n for _, n, _ in went), top(came_from), top(went_to))

    async def _not_found_counts(
        self, ids: list[UUID], period: Period
    ) -> defaultdict[UUID, list[tuple[str, int]]]:
        """Each project's addresses marked not found, with their views in
        the period, the most viewed first."""
        rows = await self.session.execute(
            self._events(select(Event.project_id, Event.path, func.count()), period)
            .where(Event.project_id.in_(ids), Event.not_found.is_(True))
            .group_by(Event.project_id, Event.path)
            .order_by(func.count().desc(), Event.path)
        )
        found: defaultdict[UUID, list[tuple[str, int]]] = defaultdict(list)
        for pid, path, count in rows.tuples():
            found[pid].append((path, count))
        return found

    def _counts(
        self,
        table: BreakdownTable,
        project: Project,
        period: Period,
        filters: Filters,
        *,
        held_back: bool = True,
    ) -> Select[Any]:
        """A report table's counts per value, unsorted, less the rows held
        back (`_held_back`). Campaigns are named in Python (_campaign_counts)."""
        if table in EVENT_COLUMNS:
            stmt = self._event_counts(EVENT_COLUMNS[table], project, period, filters)
            visits = func.count(distinct(Event.visit_id))
        elif table in VISIT_COLUMNS:
            stmt = self._visit_counts(VISIT_COLUMNS[table], project, period, filters)
            if table in RECORDED:
                stmt = stmt.where(RECORDED[table])
            visits = func.count(Visit.id)
        else:
            msg = f"{table}: not a column; campaigns are named in _campaign_counts"
            raise ValueError(msg)
        return self._held_back(stmt, project, visits) if held_back else stmt

    @staticmethod
    def _held_back(stmt: Select[Any], project: Project, visits: Any) -> Select[Any]:
        """In a consent-exempt project, the rows of fewer than MIN_VISITS
        `visits` left out."""
        if not project.consent_exempt:
            return stmt
        return stmt.having(visits >= MIN_VISITS)

    @staticmethod
    def shown(project: Project, count: int) -> int | None:
        """A count as a consent-exempt project shows it: None from 1 to
        MIN_VISITS - 1 (zero is about nobody)."""
        return None if project.consent_exempt and 0 < count < MIN_VISITS else count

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

    async def _campaign_counts(
        self, project: Project, period: Period, filters: Filters
    ) -> dict[str, Counter[str]]:
        """For each of CAMPAIGN_TABLES, the visits by what their first
        page's UTM parameters name. Empty in a consent-exempt project, which
        keeps no campaign parameters."""
        counts: dict[str, Counter[str]] = {
            table: Counter() for table in CAMPAIGN_TABLES
        }
        if project.consent_exempt:
            return counts
        rows = await self.session.execute(
            self._visits(
                select(Visit.entry_query, func.count(Visit.id)),
                period,
                project,
                filters,
            )
            .where(Visit.entry_query.contains("utm_"))
            .group_by(Visit.entry_query)
        )
        for query, count in rows.tuples():
            for table, named in CAMPAIGN_TABLES.items():
                if name := named(query):
                    counts[table][name] += count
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

    async def _goals(
        self,
        project: Project,
        period: Period,
        before_period: Period | None,
        filters: Filters,
        current: Headline,
        previous: Headline | None,
    ) -> list[dict[str, Any]]:
        """The project's goals: the counted visits that reached each, and
        their share of all counted visits (the conversion rate), in this
        period and the one compared, if any."""
        goals = await self.session.scalars(
            select(Goal)
            .where(Goal.project_id == project.id)
            .order_by(Goal.kind, Goal.value)
        )
        rows = []
        for goal in goals:
            visits, before = [
                self.shown(
                    project,
                    await self._scalar(
                        self._visits(
                            select(func.count(Visit.id)), p, project, filters
                        ).where(goal_reached(goal))
                    ),
                )
                if p
                else None
                for p in (period, before_period)
            ]
            rows.append({
                "goal": goal,
                "visits": visits,
                "previous": before,
                "rate": _pct(visits, current.visits) if visits is not None else None,
                "previous_rate": _pct(before, previous.visits)
                if before is not None and previous
                else None,
            })  # fmt: skip
        return rows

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
        visits = func.count(distinct(Event.visit_id))
        return await self._top(
            self._held_back(stmt.group_by(Event.name), project, visits)
        )

    async def _event_properties(
        self, project: Project, period: Period, filters: Filters
    ) -> list[dict[str, Any]]:
        """The properties of the filtered event: for each key, its values
        and how often each was sent, the most frequent first."""
        # ponytail: counted in Python, as JSON is queried differently by
        # each dialect; fine for thousands of events, an SQL path past that.
        rows = await self.session.execute(
            self._custom_events_of_visits(
                select(Event.properties, Event.visit_id), project, period, filters
            ).where(Event.name == filters.event)
        )
        by_key: dict[str, Counter[str]] = {}
        visits: dict[tuple[str, str], set[UUID]] = {}
        for properties, visit_id in rows.tuples():
            for key, value in properties.items():
                by_key.setdefault(key, Counter())[str(value)] += 1
                visits.setdefault((key, str(value)), set()).add(visit_id)
        if project.consent_exempt:
            for key, counts in by_key.items():
                for value in list(counts):
                    if len(visits[key, value]) < MIN_VISITS:
                        del counts[value]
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
            if counts
        ]

    def _visit_counts(
        self, column: Any, project: Project, period: Period, filters: Filters
    ) -> Select[Any]:
        """Visits per value of `column`, those without one left out (no
        entry page: a visit of custom events only)."""
        return (
            self._visits(
                select(column.label("value"), func.count(Visit.id).label("count")),
                period,
                project,
                filters,
            )
            .where(column.is_not(None))
            .group_by(column)
        )

    async def _top(self, stmt: Select[Any]) -> list[dict[str, Any]]:
        # Tie-break on the value so the order is stable.
        stmt = stmt.order_by(func.count().desc(), "value").limit(RESULTS_LIMIT)
        return [dict(row._mapping) for row in await self.session.execute(stmt)]

    async def _annotations(
        self, project: Project, period: Period, tz: ZoneInfo
    ) -> list[dict[str, Any]]:
        """The project's notes in the period, and where the chart marks them."""
        found = await self.session.scalars(
            select(Annotation)
            .where(
                Annotation.project_id == project.id,
                Annotation.at >= period.start,
                Annotation.at < period.end,
            )
            .order_by(Annotation.at)
        )
        buckets = time_buckets(period, tz)
        return [
            {
                "id": note.id,
                "at": note.at,
                "text": note.text,
                "x": chart_position(note.at, buckets, tz),
            }
            for note in found
        ]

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
            "labels": bucket_labels(period, tz),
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


def utm_parameter(name: str) -> Callable[[str], str]:
    """What names a visit by one UTM parameter (utm_medium…), from its
    first page's query string."""

    def named(query: str) -> str:
        return parse_qs(query).get(name, [""])[0].strip()

    return named


# The tables named from the UTM parameters, and how each names a visit.
CAMPAIGN_TABLES: dict[str, Callable[[str], str]] = {
    "campaigns": campaign_name,
    "mediums": utm_parameter("utm_medium"),
    "terms": utm_parameter("utm_term"),
    "contents": utm_parameter("utm_content"),
}


def reaches(goal: Goal) -> Any:
    """Whether an event reaches the goal: a page view of the page (or under
    the prefix), or a custom event of the name."""
    if goal.kind is GoalKind.PAGE:
        return and_(Event.type == EventType.PAGEVIEW, page_matches(goal.value))
    return and_(Event.type == EventType.CUSTOM, Event.name == goal.value)


def goal_reached(goal: Goal) -> Any:
    """Whether a visit reached the goal: one of its events reaches it."""
    # Correlated, so the visit's own events are looked up by its id.
    return exists().where(Event.visit_id == Visit.id, reaches(goal))


def took_in_order(moments: list[list[datetime]]) -> int:
    """How many steps a visit took in order, from the moments it reached
    each: step n counts if reached after the moment step n - 1 was."""
    after: datetime | None = None
    for taken, reached in enumerate(moments):
        later = [moment for moment in reached if after is None or moment > after]
        if not later:
            return taken
        after = min(later)
    return len(moments)


def _pct(part: int, whole: int) -> float | None:
    return part * 100 / whole if whole else None


def _as_utc(value: datetime | str) -> datetime:
    """Normalise a timestamp or a truncated hour: a string on SQLite, naive
    on PostgreSQL."""
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value.replace(tzinfo=UTC)
