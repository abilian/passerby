"""A project's report page: for its owner, and through a share link."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from litestar.di import Provide
from litestar.params import FromQuery  # noqa: TC002 - Litestar reads it at runtime
from litestar.response import Redirect

from app.litestar_app.forms import (
    RangeKey,
    range_context,
)
from app.litestar_app.services.stats import (
    FILTER_NAMES,
    AsyncStatsService,
    Filters,
    choose_range,
)

if TYPE_CHECKING:
    from zoneinfo import ZoneInfo

    from litestar import Request

    from app.models import Project

# What the report's chart draws.
Metric = Literal["visits", "pageviews"]
# Which pages the report's first breakdown lists.
PagesTab = Literal["all", "entry"]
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
    return ReportQuery(range_key, start, end, metric, pages, sources, add, value)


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
    return {
        "project": project,
        "filters": filters,
        "stats": await stats_service.get_stats(project, choice.period, tz, filters),
        "metric": query.metric,
        "pages": query.pages,
        "sources": query.sources,
        # choices other than the defaults, which the page's links carry
        **range_context(choice, now, query.start, query.end, filters, **kept),
    }
