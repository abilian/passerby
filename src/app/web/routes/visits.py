"""A project's visit log, and its export as CSV."""

from __future__ import annotations

import csv
import io
from collections.abc import (  # noqa: TC003 - Litestar reads them at runtime
    AsyncIterator,
    Sequence,
)
from typing import Annotated, Any, Literal

from advanced_alchemy.filters import LimitOffset
from dishka.integrations.litestar import FromDishka, inject
from litestar import Controller, get
from litestar.exceptions import NotFoundException
from litestar.params import FromQuery, Parameter
from litestar.response import Stream, Template
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: TC002 - Dishka

from app.accounts.models import User  # noqa: TC001 - Dishka
from app.config import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE
from app.projects.models import Project  # noqa: TC001 - Dishka
from app.reporting.stats import AsyncStatsService  # noqa: TC001 - Dishka
from app.tracking.models import Visit
from app.web.auth.guards import (
    auth_guard,
)
from app.web.repositories import (
    NEWEST_VISITS_FIRST,
    AsyncVisitRepository,
)
from app.web.routes.projects import slugify
from app.web.ui import Sidebar  # noqa: TC001 - Dishka

# Which visits the visit log shows.
Show = Literal["all", "counted", "left-out"]

CSV_BATCH = 1000


def check_visit_log(project: Project) -> None:
    """A consent-exempt project has no visit log: the CNIL's exemption
    rules out following a visitor's navigation."""
    if project.consent_exempt:
        msg = "This project is in consent-exempt mode: it keeps no visit log."
        raise NotFoundException(msg)


def shown(show: Show) -> list[Any]:
    """The condition on visits for a choice of the visit log."""
    left_out = Visit.excluded_reason.is_not(None)
    return {"all": [], "counted": [~left_out], "left-out": [left_out]}[show]


def visit_status(visit: Visit) -> str:
    """A visit's status, as the visit log names it."""
    if visit.excluded_reason:
        return visit.excluded_reason.value
    return "bounce" if visit.is_bounce else "engaged"


CSV_COLUMNS = (
    "started_utc",
    "duration_s",
    "pages",
    "entry_page",
    "referrer",
    "country",
    "browser",
    "os",
    "device",
    "asn",
    "network",
    "status",
)


def visit_csv_row(visit: Visit, path: dict[str, Any]) -> list[Any]:
    """A visit as a CSV row: what the visit log shows, nothing that could
    identify a visitor (no hash, no address)."""
    return [
        visit.started_at.isoformat(timespec="seconds"),
        round(visit.duration.total_seconds()),
        path.get("pages", 0),
        path.get("entry", ""),
        path.get("referrer", ""),
        visit.country,
        visit.browser,
        visit.os,
        visit.device_type,
        visit.asn or "",
        visit.asn_org,
        visit_status(visit),
    ]


def csv_line(values: Sequence[Any]) -> str:
    out = io.StringIO()
    csv.writer(out).writerow(values)
    return out.getvalue()


class VisitsController(Controller):
    path = "/projects"
    guards = [auth_guard]  # noqa: RUF012
    include_in_schema = False  # pages, not the API: /docs is the API's

    @get("/{project_id:uuid}/visits/")
    @inject
    async def visits(
        self,
        sidebar: FromDishka[Sidebar],
        user: FromDishka[User],
        project: FromDishka[Project],
        visit_repo: FromDishka[AsyncVisitRepository],
        stats_service: FromDishka[AsyncStatsService],
        limit: Annotated[int, Parameter(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
        offset: Annotated[int, Parameter(ge=0)] = 0,
        show: FromQuery[Show] = "counted",
    ) -> Template:
        """Recent visits: the counted ones, as the reports count them; or,
        when asked (?show=…), those left out, or all, the left out marked."""
        check_visit_log(project)
        # Ordering is required: LIMIT/OFFSET over an unordered query can
        # repeat or skip rows between pages.
        visits, total = await visit_repo.get_many_and_count(
            LimitOffset(limit=limit, offset=offset),
            *NEWEST_VISITS_FIRST,
            *shown(show),
            project_id=project.id,
        )
        paths = await stats_service.get_visit_paths([visit.id for visit in visits])
        # An empty page: is the project empty, or was everything left out?
        any_visit = bool(visits) or await visit_repo.exists(project_id=project.id)
        context = {
            "user": user,
            "sidebar": sidebar,
            "project": project,
            "visits": visits,
            "paths": paths,
            "total": total,
            "limit": limit,
            "offset": offset,
            "show": show,
            "any_visit": any_visit,
        }
        return Template("projects/visits.html", context=context)

    @get("/{project_id:uuid}/visits.csv")
    @inject
    async def visits_csv(
        self,
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
        stats_service: FromDishka[AsyncStatsService],
        show: FromQuery[Show] = "counted",
    ) -> Stream:
        """The visit log as CSV, most recent first, streamed in batches."""
        check_visit_log(project)
        query = (
            select(Visit)
            .where(Visit.project_id == project.id, *shown(show))
            .order_by(Visit.started_at.desc(), Visit.id)
            .execution_options(yield_per=CSV_BATCH)
        )

        async def rows() -> AsyncIterator[str]:
            yield csv_line(CSV_COLUMNS)
            result = await db.stream_scalars(query)
            async for batch in result.partitions(CSV_BATCH):
                paths = await stats_service.get_visit_paths([v.id for v in batch])
                for visit in batch:
                    yield csv_line(visit_csv_row(visit, paths.get(visit.id, {})))

        filename = f"visits-{slugify(project.name)}.csv"
        return Stream(
            rows(),
            media_type="text/csv; charset=utf-8",
            headers={"content-disposition": f'attachment; filename="{filename}"'},
        )
