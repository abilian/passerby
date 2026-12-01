"""A project's report page, and its tables in full: for its owner, its
viewers, and through a share link."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any, Literal

from litestar.di import Provide
from litestar.exceptions import NotFoundException
from litestar.params import (
    FromQuery,
    Parameter,
)
from litestar.response import Redirect, Stream
from sqlalchemy import select

from passerby.liveness.status import incidents_between, uptimes
from passerby.reporting.filters import FILTER_NAMES, Filters
from passerby.reporting.models import Segment
from passerby.reporting.periods import (  # Compare: read by Litestar at runtime
    Compare,
    chart_position,
    choose_range,
    time_buckets,
)
from passerby.text import lasted, when
from passerby.web.exports import csv_download, csv_line, slugify
from passerby.web.forms import (
    COMPARED_WITH,
    RangeKey,
    RememberedCompare,
    RememberedRange,
    chosen_compare,
    range_context,
)

if TYPE_CHECKING:
    from zoneinfo import ZoneInfo

    from litestar import Request
    from sqlalchemy.ext.asyncio import AsyncSession

    from passerby.projects.models import Project
    from passerby.reporting.stats import AsyncStatsService, BreakdownTable

# What the report's chart draws.
Metric = Literal["visits", "pageviews"]
# Which pages the report's first breakdown lists.
PagesTab = Literal["all", "entry", "exit"]
# Where visits came from: referring sites, or campaigns.
SourcesTab = Literal["referrers", "campaigns"]
# Browsers and systems by name, or with their versions.
VersionsTab = Literal["names", "versions"]
# Which other UTM parameter the campaign parameters' card lists.
UtmTab = Literal["mediums", "terms", "contents"]


@dataclass(frozen=True)
class ReportQuery:
    """A report's query string: the range, the views chosen, and the "Add
    filter" form's fields. Filters are read from the request itself."""

    range_key: str = ""
    start: str = ""
    end: str = ""
    metric: Metric = "visits"
    pages: PagesTab = "all"
    sources: SourcesTab = "referrers"
    add: str = ""
    value: str = ""
    compare: Compare = "previous"
    browsers: VersionsTab = "names"
    systems: VersionsTab = "names"
    utm: UtmTab = "mediums"


def read_report_query(
    range_key: RangeKey = "",
    remembered: RememberedRange = "",
    start: FromQuery[str] = "",
    end: FromQuery[str] = "",
    metric: FromQuery[Metric] = "visits",
    pages: FromQuery[PagesTab] = "all",
    sources: FromQuery[SourcesTab] = "referrers",
    add: FromQuery[str] = "",
    value: FromQuery[str] = "",
    compare: FromQuery[str] = "",
    remembered_compare: RememberedCompare = "",
    browsers: FromQuery[VersionsTab] = "names",
    systems: FromQuery[VersionsTab] = "names",
    utm: FromQuery[UtmTab] = "mediums",
) -> ReportQuery:
    """The report's query string, read by Litestar (a dependency: see
    REPORT_QUERY)."""
    return ReportQuery(
        range_key or remembered,
        start,
        end,
        metric,
        pages,
        sources,
        add,
        value,
        chosen_compare(compare, remembered_compare),
        browsers,
        systems,
        utm,
    )


# For the routes that show a report: `report_query: ReportQuery` in their
# arguments. (`query` is a name Litestar keeps for itself.)
REPORT_QUERY = {"report_query": Provide(read_report_query, sync_to_thread=False)}


async def segments_of(db: AsyncSession, project: Project) -> list[Segment]:
    """The project's saved segments, by name."""
    return list(
        await db.scalars(
            select(Segment)
            .where(Segment.project_id == project.id)
            .order_by(Segment.name)
        )
    )


async def report_page(
    request: Request,
    project: Project,
    tz: ZoneInfo,
    stats_service: AsyncStatsService,
    query: ReportQuery,
) -> dict[str, Any] | Redirect:
    """A project's report, for its owner or through a share link: its
    figures over a range (?range=7d, or ?range=custom&start=…&end=… in local
    days), narrowed by any filters (?site=…, ?page=…, ?event=…). The chart
    draws visits, or page views (?metric=pageviews); the first breakdown
    lists pages, or entry pages (?pages=entry). The "Add filter" form sends
    ?add=<filter>&value=…, redirected to the same page with that filter."""
    if query.add:
        params = {
            k: v for k, v in request.query_params.items() if k not in {"add", "value"}
        }
        if query.add in FILTER_NAMES and query.value.strip():
            params[query.add] = query.value.strip()
        # Litestar's paths come without their trailing slash; ours have one.
        path = request.url.path.rstrip("/") + "/"
        return Redirect(path=path, query_params=params)
    filters = Filters.from_query(request.query_params)
    kept = {
        name: chosen
        for name, chosen, default in (
            ("metric", query.metric, "visits"),
            ("pages", query.pages, "all"),
            ("sources", query.sources, "referrers"),
            ("compare", query.compare, "previous"),
            ("browsers", query.browsers, "names"),
            ("systems", query.systems, "names"),
            ("utm", query.utm, "mediums"),
        )
        if chosen != default
    }
    now = stats_service.now
    choice = await choose_range(
        stats_service.session,
        [project],
        query.range_key,
        tz,
        now,
        query.start,
        query.end,
    )
    stats = await stats_service.get_stats(
        project, choice.period, tz, filters, query.compare
    )
    period, db = choice.period, stats_service.session
    buckets = time_buckets(period, tz)
    # An incident's mark says when it began, and how long it lasted.
    downs = [
        (
            chart_position(incident.started_at, buckets, tz),
            f"{when(incident.started_at, tz.key)}: {site.hostname} down"
            + (
                f" for {lasted(incident.ended_at - incident.started_at)}"
                if incident.ended_at
                else ", still"
            )
            + f" ({incident.reason})",
        )
        for site, incident in await incidents_between(
            db, project.id, period.start, period.end
        )
    ]
    return {
        "project": project,
        "filters": filters,
        "stats": stats,
        "tz": tz.key,  # the viewer's, or the share link owner's
        # The notes, as the chart marks them: where, and what.
        "marks": [
            (note["x"], f"{when(note['at'], tz.key)}: {note['text']}")
            for note in stats.annotations
        ]
        + downs,
        "uptimes": await uptimes(db, project.id, now),
        "segments": await segments_of(db, project),
        "metric": query.metric,
        "pages": query.pages,
        "sources": query.sources,
        # the other tabbed cards' choices
        "tabs": {
            "browsers": query.browsers,
            "systems": query.systems,
            "utm": query.utm,
        },
        **compare_context(query.compare),
        # choices other than the defaults, which the page's links carry
        **range_context(choice, now, query.start, query.end, filters, **kept),
    }


def compare_context(compare: Compare) -> dict[str, str]:
    """What the "Compare with" menu and the pages' wording need."""
    return {"compare": compare, "compared_with": COMPARED_WITH[compare]}


@dataclass(frozen=True)
class Table:
    """How a page of details names one of the report's tables: its title,
    its first column, what it counts, the filter a row adds, and whether it
    has enough distinct values to be searched."""

    title: str
    column: str
    counts: str
    key: str = ""
    searchable: bool = False


TABLES: dict[BreakdownTable, Table] = {
    "pages": Table("Pages", "Page", "Page views", "page", searchable=True),
    "entry-pages": Table("Entry pages", "Page", "Visits", "page", searchable=True),
    "exit-pages": Table("Exit pages", "Page", "Visits", "page", searchable=True),
    "engagement": Table("Engagement", "Page", "Page views", "page", searchable=True),
    "referrers": Table(
        "Referrers", "Referrer", "Page views", "referrer", searchable=True
    ),
    "campaigns": Table("Campaigns", "Campaign", "Visits", searchable=True),
    "sites": Table("Sites", "Site", "Page views", "site"),
    "countries": Table("Countries", "Country", "Visits", "country"),
    "browsers": Table("Browsers", "Browser", "Visits", "browser"),
    "systems": Table("Operating systems", "Operating system", "Visits", "os"),
    "devices": Table("Devices", "Device", "Visits", "device"),
    "browser-versions": Table(
        "Browser versions", "Browser", "Visits", "browser_version", searchable=True
    ),
    "system-versions": Table(
        "System versions", "Operating system", "Visits", "os_version", searchable=True
    ),
    "screens": Table("Screen sizes", "Screen size", "Visits", "screen"),
    "languages": Table("Languages", "Language", "Visits", "language"),
    "mediums": Table("Campaign mediums", "Medium", "Visits", searchable=True),
    "terms": Table("Campaign terms", "Term", "Visits", searchable=True),
    "contents": Table("Campaign contents", "Content", "Visits", searchable=True),
}


def table_named(name: str) -> BreakdownTable:
    """A table's name from an address: one of TABLES, or "not found"."""
    for table in TABLES:
        if table == name:
            return table
    raise NotFoundException(detail="No such table")


@dataclass(frozen=True)
class DetailsQuery:
    """A page of details' query string: the range, the search, the page.
    Filters are read from the request itself."""

    range_key: str = ""
    start: str = ""
    end: str = ""
    q: str = ""
    page: int = 1
    compare: Compare = "previous"


def read_details_query(
    range_key: RangeKey = "",
    remembered: RememberedRange = "",
    start: FromQuery[str] = "",
    end: FromQuery[str] = "",
    q: FromQuery[str] = "",
    # Not `page`: that is the page filter (?page=/pricing).
    p: Annotated[int, Parameter(ge=1)] = 1,
    compare: FromQuery[str] = "",
    remembered_compare: RememberedCompare = "",
) -> DetailsQuery:
    return DetailsQuery(
        range_key or remembered,
        start,
        end,
        q.strip(),
        p,
        chosen_compare(compare, remembered_compare),
    )


DETAILS_QUERY = {"details_query": Provide(read_details_query, sync_to_thread=False)}


async def details_page(
    request: Request,
    project: Project,
    tz: ZoneInfo,
    stats_service: AsyncStatsService,
    table: str,
    query: DetailsQuery,
    *,
    every_row: bool = False,
) -> dict[str, Any]:
    """One of a project's report tables in full, for its owner or through
    a share link: over the report's range and filters, a page of its rows
    (?p=2), or `every_row` (for its CSV), those containing a text (?q=…)
    for the tables that have many values."""
    name = table_named(table)
    meta = TABLES[name]
    filters = Filters.from_query(request.query_params)
    now = stats_service.now
    choice = await choose_range(
        stats_service.session,
        [project],
        query.range_key,
        tz,
        now,
        query.start,
        query.end,
    )
    search = query.q if meta.searchable else ""
    breakdown = await stats_service.get_breakdown(
        project,
        choice.period,
        filters,
        name,
        search,
        query.page,
        query.compare,
        every_row=every_row,
    )
    return {
        "project": project,
        "filters": filters,
        "table": meta,
        "breakdown": breakdown,
        "engagement": await stats_service.get_engagement(
            project, choice.period, filters, [row["value"] for row in breakdown.rows]
        )
        if name == "engagement"
        else {},
        "q": search,
        "page": query.page,
        **compare_context(query.compare),
        # links carry a comparison other than the default
        **range_context(
            choice,
            now,
            query.start,
            query.end,
            filters,
            q=search,
            **({} if query.compare == "previous" else {"compare": query.compare}),
        ),
    }


async def flow_page(
    request: Request,
    project: Project,
    tz: ZoneInfo,
    stats_service: AsyncStatsService,
    query: DetailsQuery,
) -> dict[str, Any]:
    """Where the views of a page (?page=/pricing, or a prefix: /docs/*)
    came from and went to, within each visit, over the report's range
    and filters; see `AsyncStatsService.get_flow`. Not found without a
    page."""
    filters = Filters.from_query(request.query_params)
    if not filters.page:
        raise NotFoundException(detail="No page")
    now = stats_service.now
    choice = await choose_range(
        stats_service.session,
        [project],
        query.range_key,
        tz,
        now,
        query.start,
        query.end,
    )
    return {
        "project": project,
        "filters": filters,
        "flow": await stats_service.get_flow(project, choice.period, filters),
        **range_context(choice, now, query.start, query.end, filters),
    }


def details_csv(project: Project, table: str, page: dict[str, Any]) -> Stream:
    """A table in full as CSV, from `details_page(..., every_row=True)`: the
    columns of its page, values as stored (country codes, `fr`), figures
    held back left empty."""
    meta: Table = page["table"]
    rows = page["breakdown"].rows
    total = page["breakdown"].total
    compare = page["compare"]
    engagement = page["engagement"]
    header = [meta.column, meta.counts]
    if engagement:
        header += [column for _, column in ENGAGEMENT_CSV]
    else:
        header.append("Share (%)")
        if compare != "none":
            header.append(page["compared_with"].capitalize())

    def line(row: dict[str, Any]) -> list[Any]:
        values: list[Any] = [row["value"], row["count"]]
        if engagement:
            measured = engagement[row["value"]]
            return values + [
                _rounded(getattr(measured, name)) for name, _ in ENGAGEMENT_CSV
            ]
        values.append(round(row["count"] * 100 / total, 1) if total else "")
        if compare != "none":
            values.append("" if row["previous"] is None else row["previous"])
        return values

    lines = [csv_line(header), *(csv_line(line(row)) for row in rows)]
    return csv_download(lines, f"{table}-{slugify(project.name)}.csv")


def flow_csv(project: Project, page: dict[str, Any]) -> Stream:
    """A page's flow as CSV, from `flow_page`: where its views came from,
    then where they went, with their share of the page's views."""
    flow = page["flow"]
    lines = [csv_line(["Direction", "Kind", "Value", "Views", "Share (%)"])]
    for direction, steps in (("came from", flow.came_from), ("went to", flow.went_to)):
        lines += [
            csv_line(
                [
                    direction,
                    step.kind,
                    step.value,
                    step.views,
                    round(step.views * 100 / flow.views, 1) if flow.views else "",
                ]
            )
            for step in steps
        ]
    return csv_download(lines, f"flow-{slugify(project.name)}.csv")


# The engagement table's figures (stats.Engagement), and the CSV's column
# for each.
ENGAGEMENT_CSV = (
    ("time", "Median time (s)"),
    ("scroll", "Median scroll (%)"),
    ("lcp_ms", "LCP, 75th percentile (ms)"),
    ("inp_ms", "INP, 75th percentile (ms)"),
    ("cls", "CLS, 75th percentile"),
    ("load_time", "Load time, 75th percentile (ms)"),
)


def _rounded(value: float | None) -> float | int | str:
    """A measure as the CSV writes it: two decimals at most, a whole number
    without any, or empty."""
    if value is None:
        return ""
    rounded = round(value, 2)
    return int(rounded) if rounded.is_integer() else rounded
