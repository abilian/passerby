"""A project's report, and its tables in full."""

from __future__ import annotations

from uuid import UUID  # noqa: TC003 - Litestar reads it at runtime
from zoneinfo import ZoneInfo

from dishka.integrations.litestar import FromDishka, inject
from litestar import Controller, Request, get
from litestar.di import NamedDependency  # noqa: TC002 - Litestar reads it
from litestar.params import FromPath  # noqa: TC002 - Litestar reads it at runtime
from litestar.response import Redirect, Stream, Template
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: TC002 - Dishka

from passerby.accounts.models import User  # noqa: TC001 - Dishka
from passerby.accounts.roles import Permission
from passerby.organizations.access import Access  # noqa: TC001 - Dishka
from passerby.projects.models import (
    ProjectStar,
)
from passerby.reporting.attention import find_attention
from passerby.reporting.stats import AsyncStatsService  # noqa: TC001 - Dishka
from passerby.web.auth.guards import (
    auth_guard,
    get_project,
)
from passerby.web.pages import (
    DETAILS_QUERY,
    REPORT_QUERY,
    DetailsQuery,
    ReportQuery,
    details_csv,
    details_page,
    flow_csv,
    flow_page,
    report_page,
)
from passerby.web.ui import Sidebar  # noqa: TC001 - Dishka


class ReportsController(Controller):
    path = "/projects"
    guards = [auth_guard]  # noqa: RUF012
    include_in_schema = False  # pages, not the API: /docs is the API's

    @get("/{project_id:uuid}/", dependencies=REPORT_QUERY)
    @inject
    async def report(
        self,
        project_id: FromPath[UUID],
        sidebar: FromDishka[Sidebar],
        request: Request,
        user: FromDishka[User],
        access: FromDishka[Access],
        db: FromDishka[AsyncSession],
        stats_service: FromDishka[AsyncStatsService],
        report_query: NamedDependency[ReportQuery],
    ) -> Template | Redirect:
        """The project's figures over a range; see `report_page`. Those who
        only read the project get no link to its other pages."""
        project = await get_project(access, project_id, user, Permission.READ)
        page = await report_page(
            request,
            project,
            ZoneInfo(user.timezone),
            stats_service,
            report_query,
        )
        if isinstance(page, Redirect):
            return page
        read_only = not await access.may(user, Permission.UPDATE, project)
        context = {
            "user": user,
            "sidebar": sidebar,
            "read_only": read_only,
            # For those who set it up to act on, as the bell's page lists them.
            "alerts": []
            if read_only
            else [
                problem
                for _, problem in (
                    await find_attention(stats_service, user, [project], is_staff=False)
                ).problems
            ],
            "starred": await db.scalar(
                select(ProjectStar.id).where(
                    ProjectStar.user_id == user.id,
                    ProjectStar.project_id == project.id,
                )
            )
            is not None,
            **page,
        }
        return Template("projects/report.html", context=context)

    @get("/{project_id:uuid}/details/{table:str}/", dependencies=DETAILS_QUERY)
    @inject
    async def details(
        self,
        project_id: FromPath[UUID],
        table: FromPath[str],
        sidebar: FromDishka[Sidebar],
        request: Request,
        user: FromDishka[User],
        access: FromDishka[Access],
        stats_service: FromDishka[AsyncStatsService],
        details_query: NamedDependency[DetailsQuery],
    ) -> Template:
        """One of the report's tables in full; see `details_page`."""
        project = await get_project(access, project_id, user, Permission.READ)
        page = await details_page(
            request,
            project,
            ZoneInfo(user.timezone),
            stats_service,
            table,
            details_query,
        )
        context = {"user": user, "sidebar": sidebar, **page}
        return Template("projects/details.html", context=context)

    @get("/{project_id:uuid}/flow/", dependencies=DETAILS_QUERY)
    @inject
    async def flow(
        self,
        project_id: FromPath[UUID],
        sidebar: FromDishka[Sidebar],
        request: Request,
        user: FromDishka[User],
        access: FromDishka[Access],
        stats_service: FromDishka[AsyncStatsService],
        details_query: NamedDependency[DetailsQuery],
    ) -> Template:
        """Where a page's views came from and went to; see `flow_page`."""
        project = await get_project(access, project_id, user, Permission.READ)
        page = await flow_page(
            request, project, ZoneInfo(user.timezone), stats_service, details_query
        )
        context = {"user": user, "sidebar": sidebar, **page}
        return Template("projects/flow.html", context=context)

    @get("/{project_id:uuid}/live/")
    @inject
    async def live(
        self,
        project_id: FromPath[UUID],
        sidebar: FromDishka[Sidebar],
        user: FromDishka[User],
        access: FromDishka[Access],
        stats_service: FromDishka[AsyncStatsService],
    ) -> Template:
        """The project's last 30 minutes, refreshed by the page every 15
        seconds; the latest visits for those who set it up, outside
        consent-exempt mode, as the visit log has them."""
        project = await get_project(access, project_id, user, Permission.READ)
        sets_up = await access.may(user, Permission.UPDATE, project)
        context = {
            "user": user,
            "sidebar": sidebar,
            "project": project,
            "read_only": not sets_up,
            "now": stats_service.now,
            "live": await stats_service.get_live(project, with_visits=sets_up),
        }
        return Template("projects/live.html", context=context)

    @get("/{project_id:uuid}/details/{table:str}/csv", dependencies=DETAILS_QUERY)
    @inject
    async def details_as_csv(
        self,
        project_id: FromPath[UUID],
        table: FromPath[str],
        request: Request,
        user: FromDishka[User],
        access: FromDishka[Access],
        stats_service: FromDishka[AsyncStatsService],
        details_query: NamedDependency[DetailsQuery],
    ) -> Stream:
        """One of the report's tables in full, every row, as CSV."""
        project = await get_project(access, project_id, user, Permission.READ)
        page = await details_page(
            request,
            project,
            ZoneInfo(user.timezone),
            stats_service,
            table,
            details_query,
            every_row=True,
        )
        return details_csv(project, table, page)

    @get("/{project_id:uuid}/flow/csv", dependencies=DETAILS_QUERY)
    @inject
    async def flow_as_csv(
        self,
        project_id: FromPath[UUID],
        request: Request,
        user: FromDishka[User],
        access: FromDishka[Access],
        stats_service: FromDishka[AsyncStatsService],
        details_query: NamedDependency[DetailsQuery],
    ) -> Stream:
        """A page's flow as CSV."""
        project = await get_project(access, project_id, user, Permission.READ)
        page = await flow_page(
            request, project, ZoneInfo(user.timezone), stats_service, details_query
        )
        return flow_csv(project, page)
