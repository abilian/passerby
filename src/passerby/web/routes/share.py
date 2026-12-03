"""Shared reports: a project's report, read-only, for whoever holds one of
its share links. No account, no session: the link is the key."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from dishka.integrations.litestar import FromDishka, inject
from litestar import Controller, Request, get, post
from litestar.di import NamedDependency  # noqa: TC002 - Litestar reads it
from litestar.exceptions import NotFoundException
from litestar.params import (  # noqa: TC002 - Litestar reads them at runtime
    FromPath,
)
from litestar.response import Redirect, Stream, Template
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: TC002 - Dishka

from passerby.alerts.models import ReportRecipient
from passerby.organizations.access import editors, first_timezone
from passerby.projects.models import Project
from passerby.reporting.stats import AsyncStatsService  # noqa: TC001 - Dishka
from passerby.sharing.models import ShareLink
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

if TYPE_CHECKING:
    from zoneinfo import ZoneInfo

# The token is in the URL: search engines must not list a page someone
# pasted somewhere. (Links to other sites don't pass it on as a Referer:
# every page's Referrer-Policy is same-origin, see security.py.)
PRIVATE_PAGE = {"X-Robots-Tag": "noindex"}


@dataclass(frozen=True)
class Shared:
    """What a share link opens: the project, the link, and the timezone the
    shared pages' days are in, its organization's first owner's."""

    project: Project
    link: ShareLink
    tz: ZoneInfo


async def shared(db: AsyncSession, token: str) -> Shared:
    """What a share link opens. A revoked or mistyped link is a plain "not
    found"."""
    found = (
        await db.execute(
            select(Project, ShareLink).join(ShareLink).where(ShareLink.token == token)
        )
    ).one_or_none()
    if found is None:
        raise NotFoundException(detail="No such link")
    project, link = found
    people = await editors(db, [project.organization_id])
    return Shared(project, link, first_timezone(people[project.organization_id]))


def page_headers(link: ShareLink) -> dict[str, str]:
    """A shared page's headers: framed only by the sites the link names
    (in place of the X-Frame-Options: DENY of every other page)."""
    if not link.embed_on:
        return PRIVATE_PAGE
    return {
        **PRIVATE_PAGE,
        "Content-Security-Policy": f"frame-ancestors {link.embed_on}",
    }


def framed(request: Request, page: dict[str, Any]) -> dict[str, Any]:
    """With ?embed, a page for another site's frame: without the page's
    footer (nor the report's header), and with links that keep ?embed."""
    if "embed" not in request.query_params:
        return page
    url_with = page["url_with"]
    return {
        **page,
        "embed": True,
        "url_with": lambda **changes: url_with(embed="1", **changes),
        "kept_params": {**page["kept_params"], "embed": "1"},
    }


class ShareController(Controller):
    path = "/share"
    include_in_schema = False

    @get("/{token:str}/", dependencies=REPORT_QUERY)
    @inject
    async def report(
        self,
        token: FromPath[str],
        request: Request,
        db: FromDishka[AsyncSession],
        stats_service: FromDishka[AsyncStatsService],
        report_query: NamedDependency[ReportQuery],
    ) -> Template | Redirect:
        """The report a share link opens, in its organization's timezone. A revoked
        or mistyped link is a plain "not found"."""
        opened = await shared(db, token)
        project = opened.project
        page = await report_page(
            request,
            project,
            opened.tz,
            stats_service,
            report_query,
        )
        if isinstance(page, Redirect):
            return page
        return Template(
            "share/report.html",
            context={"read_only": True, **framed(request, page)},
            headers=page_headers(opened.link),
        )

    @get("/{token:str}/details/{table:str}/", dependencies=DETAILS_QUERY)
    @inject
    async def details(
        self,
        token: FromPath[str],
        table: FromPath[str],
        request: Request,
        db: FromDishka[AsyncSession],
        stats_service: FromDishka[AsyncStatsService],
        details_query: NamedDependency[DetailsQuery],
    ) -> Template:
        """One of the shared report's tables in full."""
        opened = await shared(db, token)
        project = opened.project
        page = await details_page(
            request,
            project,
            opened.tz,
            stats_service,
            table,
            details_query,
        )
        return Template(
            "share/details.html",
            context=framed(request, page),
            headers=page_headers(opened.link),
        )

    @get("/{token:str}/flow/", dependencies=DETAILS_QUERY)
    @inject
    async def flow(
        self,
        token: FromPath[str],
        request: Request,
        db: FromDishka[AsyncSession],
        stats_service: FromDishka[AsyncStatsService],
        details_query: NamedDependency[DetailsQuery],
    ) -> Template:
        """Where a page of the shared report was reached from, and left for."""
        opened = await shared(db, token)
        project = opened.project
        page = await flow_page(
            request, project, opened.tz, stats_service, details_query
        )
        return Template(
            "share/flow.html",
            context=framed(request, page),
            headers=page_headers(opened.link),
        )

    @get("/{token:str}/details/{table:str}/csv", dependencies=DETAILS_QUERY)
    @inject
    async def details_as_csv(
        self,
        token: FromPath[str],
        table: FromPath[str],
        request: Request,
        db: FromDishka[AsyncSession],
        stats_service: FromDishka[AsyncStatsService],
        details_query: NamedDependency[DetailsQuery],
    ) -> Stream:
        """One of the shared report's tables in full, as CSV."""
        opened = await shared(db, token)
        project = opened.project
        page = await details_page(
            request,
            project,
            opened.tz,
            stats_service,
            table,
            details_query,
            every_row=True,
        )
        csv = details_csv(project, table, page)
        csv.headers.update(PRIVATE_PAGE)
        return csv

    @get("/{token:str}/flow/csv", dependencies=DETAILS_QUERY)
    @inject
    async def flow_as_csv(
        self,
        token: FromPath[str],
        request: Request,
        db: FromDishka[AsyncSession],
        stats_service: FromDishka[AsyncStatsService],
        details_query: NamedDependency[DetailsQuery],
    ) -> Stream:
        """A page of the shared report's flow, as CSV."""
        opened = await shared(db, token)
        project = opened.project
        page = await flow_page(
            request, project, opened.tz, stats_service, details_query
        )
        csv = flow_csv(project, page)
        csv.headers.update(PRIVATE_PAGE)
        return csv


class ReportStopController(Controller):
    """The link at the foot of a report sent to an address without an
    account: opened, it asks; posted, from the page or by a mail client's
    unsubscribe button (RFC 8058), it stops the reports. Mail scanners open
    links: a visit alone stops nothing."""

    path = "/reports/stop/{token:str}"
    include_in_schema = False

    @get("/")
    @inject
    async def ask(self, token: FromPath[str], db: FromDishka[AsyncSession]) -> Template:
        found = (
            await db.execute(
                select(ReportRecipient, Project)
                .join(Project, Project.id == ReportRecipient.project_id)
                .where(ReportRecipient.token == token)
            )
        ).one_or_none()
        context = {"token": token, "recipient": None, "project": None}
        if found is not None:
            context["recipient"], context["project"] = found
        return Template(
            "report_stop.html",
            context=context,
            status_code=200 if found else 404,
            headers=PRIVATE_PAGE,
        )

    @post("/", status_code=200)
    @inject
    async def stop(
        self, token: FromPath[str], db: FromDishka[AsyncSession]
    ) -> Template:
        """Done, whether it was still sent or not: a second click, or the
        mail client's and the page's, says the same."""
        await db.execute(delete(ReportRecipient).where(ReportRecipient.token == token))
        return Template(
            "report_stop.html", context={"stopped": True}, headers=PRIVATE_PAGE
        )
