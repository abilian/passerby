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
from litestar.response import Redirect

from app.liveness.status import incidents_between, uptimes
from app.reporting.filters import FILTER_NAMES, Filters
from app.reporting.periods import chart_position, choose_range, time_buckets
from app.text import lasted, when
from app.web.forms import (
    RangeKey,
    RememberedRange,
    range_context,
)

if TYPE_CHECKING:
    from zoneinfo import ZoneInfo

    from litestar import Request

    from app.projects.models import Project
    from app.reporting.stats import AsyncStatsService, BreakdownTable

# What the report's chart draws.
Metric = Literal["visits", "pageviews"]
# Which pages the report's first breakdown lists.
PagesTab = Literal["all", "entry", "exit"]
# Where visits came from: referring sites, or campaigns.
SourcesTab = Literal["referrers", "campaigns"]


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
) -> ReportQuery:
    """The report's query string, read by Litestar (a dependency: see
    REPORT_QUERY)."""
    return ReportQuery(
        range_key or remembered, start, end, metric, pages, sources, add, value
    )


# For the routes that show a report: `report_query: ReportQuery` in their
# arguments. (`query` is a name Litestar keeps for itself.)
REPORT_QUERY = {"report_query": Provide(read_report_query, sync_to_thread=False)}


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
    stats = await stats_service.get_stats(project, choice.period, tz, filters)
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
        "metric": query.metric,
        "pages": query.pages,
        "sources": query.sources,
        # choices other than the defaults, which the page's links carry
        **range_context(choice, now, query.start, query.end, filters, **kept),
    }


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


def read_details_query(
    range_key: RangeKey = "",
    remembered: RememberedRange = "",
    start: FromQuery[str] = "",
    end: FromQuery[str] = "",
    q: FromQuery[str] = "",
    # Not `page`: that is the page filter (?page=/pricing).
    p: Annotated[int, Parameter(ge=1)] = 1,
) -> DetailsQuery:
    return DetailsQuery(range_key or remembered, start, end, q.strip(), p)


DETAILS_QUERY = {"details_query": Provide(read_details_query, sync_to_thread=False)}


async def details_page(
    request: Request,
    project: Project,
    tz: ZoneInfo,
    stats_service: AsyncStatsService,
    table: str,
    query: DetailsQuery,
) -> dict[str, Any]:
    """One of a project's report tables in full, for its owner or through
    a share link: over the report's range and filters, a page of its rows
    (?p=2), those containing a text (?q=…) for the tables that have
    many values."""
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
        project, choice.period, filters, name, search, query.page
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
        **range_context(choice, now, query.start, query.end, filters, q=search),
    }
