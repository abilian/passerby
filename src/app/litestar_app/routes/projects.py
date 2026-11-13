"""Projects: create, configure, report."""

from __future__ import annotations

import csv
import io
import re
import secrets
from collections.abc import (  # noqa: TC003 - Litestar reads them at runtime
    AsyncIterator,
    Sequence,
)
from dataclasses import dataclass
from typing import Annotated, Any, Literal
from uuid import UUID  # noqa: TC003 - Litestar reads it at runtime
from zoneinfo import ZoneInfo

from advanced_alchemy.filters import LimitOffset, OrderBy
from dishka.integrations.litestar import FromDishka, inject
from litestar import Controller, Request, Response, get, post
from litestar.datastructures import (
    UploadFile,  # noqa: TC002 - Litestar reads it at runtime
)
from litestar.di import NamedDependency  # noqa: TC002 - Litestar reads it
from litestar.enums import RequestEncodingType
from litestar.exceptions import (
    ClientException,
    NotFoundException,
    PermissionDeniedException,
)
from litestar.params import Body, FromPath, FromQuery, Parameter
from litestar.response import Redirect, Stream, Template
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: TC002 - Dishka

from app.litestar_app.auth.guards import (
    auth_guard,
    get_owned_project,
    get_readable_project,
    staff_guard,
    superuser_guard,
)
from app.litestar_app.config import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE
from app.litestar_app.forms import (
    FormBody,
    FormError,
    RangeKey,
    parse_asn,
    parse_asns,
    parse_countries,
    parse_domain,
    parse_networks,
    parse_patterns,
    parse_retention,
    range_context,
)
from app.litestar_app.reapply import reapply_rules
from app.litestar_app.report import (
    DETAILS_QUERY,
    REPORT_QUERY,
    DetailsQuery,
    ReportQuery,
    details_page,
    report_page,
)
from app.litestar_app.repositories import (
    NEWEST_VISITS_FIRST,
    AsyncProjectRepository,
    AsyncUnclaimedHostRepository,
    AsyncVisitRepository,
)
from app.litestar_app.rules import (
    add_hosting_network,
    add_spam_referrer,
    looks_like_hosting,
)
from app.litestar_app.services.icons import (
    MAX_ICON_BYTES,
    IconError,
    IconFetcher,
    as_icon,
    set_icon,
)
from app.litestar_app.services.stats import (
    AsyncStatsService,
    choose_range,
)
from app.litestar_app.ui import Sidebar  # noqa: TC001 - Dishka
from app.models import (
    Event,
    HostPattern,
    Project,
    ProjectStar,
    ProjectViewer,
    ShareLink,
    Site,
    UnclaimedHost,
    User,
    Visit,
)
from app.models.auth import normalize_email
from app.models.project import (
    StatusEnum,
    candidate_patterns,
)
from app.utils import utcnow

# Which visits the visit log shows.
Show = Literal["all", "counted", "left-out"]
CSV_BATCH = 1000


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


@dataclass
class ProjectForm:
    """The create and settings forms. Checkboxes are absent when unticked."""

    name: str
    patterns: str = ""
    respect_dnt: str = ""
    ignored_ips: str = ""
    blocked_countries: str = ""
    excluded_asns: str = ""
    retention_days: str = ""


@dataclass
class RangeForm:
    """The displayed period, carried by a form."""

    range: str = ""
    start: str = ""
    end: str = ""


@dataclass
class LeaveOutForm(RangeForm):
    """A counted network to leave out, from the filtering page."""

    asn: str = ""
    org: str = ""
    everywhere: str = ""  # an administrator's choice: every project


@dataclass
class SpamForm(RangeForm):
    """A counted referrer to add to the spam list, from the filtering page."""

    domain: str = ""


@dataclass
class AttachForm:
    project_id: UUID
    pattern: str


def csv_line(values: Sequence[Any]) -> str:
    out = io.StringIO()
    csv.writer(out).writerow(values)
    return out.getvalue()


def slugify(name: str) -> str:
    """A name fit for a file name: letters, digits and dashes."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "project"


def suggested_patterns(hostname: str) -> list[str]:
    """Patterns that would claim a hostname: itself, or a wildcard over a
    parent domain (never over a top-level domain alone)."""
    return [
        p for p in candidate_patterns(hostname) if "*" not in p or p.count(".") >= 2
    ]


async def apply_form(db: AsyncSession, project: Project, form: ProjectForm) -> None:
    """Validate the whole form, then copy it onto the project; on FormError
    the project is left as it was."""
    name = form.name.strip()
    if not name:
        msg = "The name is required."
        raise FormError(msg)
    patterns = parse_patterns(form.patterns)
    taken = await db.scalars(
        select(HostPattern.pattern)
        .where(HostPattern.pattern.in_(patterns))
        .where(HostPattern.project_id != project.id)
    )
    if taken_list := list(taken):
        msg = f"Already claimed by another project: {', '.join(taken_list)}"
        raise FormError(msg)

    ignored_ips = parse_networks(form.ignored_ips)
    blocked_countries = parse_countries(form.blocked_countries)
    excluded_asns = parse_asns(form.excluded_asns)
    retention_days = parse_retention(form.retention_days)

    project.name = name
    project.respect_dnt = bool(form.respect_dnt)
    project.ignored_ips = ignored_ips
    project.blocked_countries = blocked_countries
    project.excluded_asns = excluded_asns
    project.retention_days = retention_days
    existing = {p.pattern: p for p in project.host_patterns}
    project.host_patterns = [
        existing.get(pattern) or HostPattern(pattern=pattern) for pattern in patterns
    ]


def project_form(project: Project) -> ProjectForm:
    """The settings form, filled in with the project's settings."""
    return ProjectForm(
        name=project.name,
        patterns="\n".join(p.pattern for p in project.host_patterns),
        respect_dnt="on" if project.respect_dnt else "",
        ignored_ips=project.ignored_ips,
        blocked_countries=project.blocked_countries,
        excluded_asns=project.excluded_asns,
        retention_days=str(project.retention_days or ""),
    )


async def settings_page(
    db: AsyncSession,
    user: User,
    sidebar: Sidebar,
    project: Project,
    form: ProjectForm,
    *,
    status_code: int = 200,
    **messages: str,
) -> Template:
    """The project's settings, with the form as given, and what went wrong
    or was refused (`error`, `icon_error`, `viewer_error`)."""
    context = {
        "user": user,
        "sidebar": sidebar,
        "project": project,
        "form": form,
        "sites": await project_sites(db, project),
        "share_links": await share_links(db, project),
        "viewers": await project_viewers(db, project),
        **messages,
    }
    return Template("projects/form.html", context=context, status_code=status_code)


async def unclaimed_page(
    user: User,
    sidebar: Sidebar,
    host_repo: AsyncUnclaimedHostRepository,
    error: str = "",
    *,
    status_code: int = 200,
) -> Template:
    """Hostnames that sent hits but match no project, latest first. They
    can be attached to one of the user's active projects."""
    hosts = await host_repo.get_many(
        OrderBy(field_name="last_seen_at", sort_order="desc")
    )
    context = {
        "user": user,
        "sidebar": sidebar,
        "hosts": [(host, suggested_patterns(host.hostname)) for host in hosts],
        "projects": sidebar.projects,
        "error": error,
    }
    return Template("projects/unclaimed.html", context=context, status_code=status_code)


async def back_after_reapplying(
    db: AsyncSession, user: User, project: Project, data: RangeForm, **params: str
) -> Redirect:
    """Re-apply the rules to the visits since the period's start, and go back
    to the filtering page, which says how many changed."""
    tz = ZoneInfo(user.timezone)
    choice = await choose_range(
        db, [project], data.range, tz, utcnow(), data.start, data.end
    )
    changes = await reapply_rules(db, [project], since=choice.period.start)
    params |= {"range": choice.key, "reapplied": str(sum(changes.values()))}
    if choice.key == "custom":
        params |= {"start": data.start, "end": data.end}
    return Redirect(path=f"/projects/{project.id}/filtering/", query_params=params)


async def project_sites(db: AsyncSession, project: Project) -> list[Site]:
    """The sites the project's patterns caught so far, by hostname."""
    stmt = select(Site).where(Site.project_id == project.id).order_by(Site.hostname)
    return list(await db.scalars(stmt))


async def share_links(db: AsyncSession, project: Project) -> list[ShareLink]:
    """The project's share links, the oldest first."""
    return list(
        await db.scalars(
            select(ShareLink)
            .where(ShareLink.project_id == project.id)
            .order_by(ShareLink.created_at)
        )
    )


async def project_viewers(db: AsyncSession, project: Project) -> list[Any]:
    """Who may read the project's report besides its owner: (id, email)."""
    rows = await db.execute(
        select(ProjectViewer.id, User.email)
        .join(User, User.id == ProjectViewer.user_id)
        .where(ProjectViewer.project_id == project.id)
        .order_by(User.email)
    )
    return list(rows.tuples())


async def delete_project(db: AsyncSession, project: Project) -> None:
    """Delete a project and all its data, children first."""
    for model in (Event, Visit, Site, ShareLink, ProjectViewer, ProjectStar):
        await db.execute(delete(model).where(model.project_id == project.id))
    await db.delete(project)


@dataclass
class ShareForm:
    label: str = ""


@dataclass
class ViewerForm:
    email: str = ""


@dataclass
class StarForm:
    next: str = ""  # the project's page, with its range and filters


class ProjectsController(Controller):
    path = "/projects"
    guards = [auth_guard]  # noqa: RUF012
    include_in_schema = False  # pages, not the API: /docs is the API's

    @get("/")
    @inject
    async def list_projects(
        self, sidebar: FromDishka[Sidebar], user: FromDishka[User]
    ) -> Template:
        """The user's projects and the hostnames they claim."""
        projects = [*sidebar.projects, *sidebar.archived]
        context = {"user": user, "sidebar": sidebar, "projects": projects}
        return Template("projects/list.html", context=context)

    @get("/search/")
    @inject
    async def search(
        self,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        db: FromDishka[AsyncSession],
        q: FromQuery[str] = "",
    ) -> Template | Redirect:
        """The user's projects whose name, hostnames or sites contain the
        words; straight to the project when only one does."""
        words = q.lower().split()
        projects = [*sidebar.projects, *sidebar.archived]
        sites = await db.execute(
            select(Site.project_id, Site.hostname).where(
                Site.project_id.in_([p.id for p in projects])
            )
        )
        hostnames: dict[Any, list[str]] = {}
        for project_id, hostname in sites.tuples():
            hostnames.setdefault(project_id, []).append(hostname)

        def text(project: Project) -> str:
            patterns = [p.pattern for p in project.host_patterns]
            return " ".join(
                [project.name, *patterns, *hostnames.get(project.id, [])]
            ).lower()

        found = [p for p in projects if words and all(w in text(p) for w in words)]
        if len(found) == 1:
            return Redirect(path=f"/projects/{found[0].id}/")
        context = {
            "user": user,
            "sidebar": sidebar,
            "q": q,
            "found": found,
            "hostnames": hostnames,
        }
        return Template("projects/search.html", context=context)

    @get("/create/")
    @inject
    async def create_form(
        self, user: FromDishka[User], sidebar: FromDishka[Sidebar]
    ) -> Template:
        form = ProjectForm(name="", respect_dnt="on")
        return Template(
            "projects/form.html",
            context={"user": user, "sidebar": sidebar, "form": form},
        )

    @post("/create/")
    @inject
    async def create(
        self,
        sidebar: FromDishka[Sidebar],
        user: FromDishka[User],
        db: FromDishka[AsyncSession],
        icons: FromDishka[IconFetcher],
        data: Annotated[ProjectForm, FormBody],
    ) -> Redirect | Template:
        project = Project(name="", owner_id=user.id, host_patterns=[])
        try:
            await apply_form(db, project, data)
        except FormError as e:
            context = {"user": user, "sidebar": sidebar, "form": data, "error": str(e)}
            return Template("projects/form.html", context=context, status_code=400)
        # Before any write: the fetch takes up to 10 s, and an open write
        # transaction would hold the tracker's writes back meanwhile (SQLite).
        await icons.refresh(project)
        db.add(project)
        await db.flush()
        return Redirect(path=f"/projects/{project.id}/")

    @get("/unclaimed/", guards=[staff_guard])
    @inject
    async def unclaimed(
        self,
        sidebar: FromDishka[Sidebar],
        user: FromDishka[User],
        host_repo: FromDishka[AsyncUnclaimedHostRepository],
    ) -> Template:
        return await unclaimed_page(user, sidebar, host_repo)

    @post("/unclaimed/{host_id:uuid}/attach/", guards=[staff_guard])
    @inject
    async def attach(
        self,
        host_id: FromPath[UUID],
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        db: FromDishka[AsyncSession],
        project_repo: FromDishka[AsyncProjectRepository],
        host_repo: FromDishka[AsyncUnclaimedHostRepository],
        data: Annotated[AttachForm, FormBody],
    ) -> Redirect | Template:
        """Claim the hostname for one of the user's projects."""
        project = await get_owned_project(project_repo, data.project_id, user)
        host = await db.get(UnclaimedHost, host_id)
        if host is None:
            raise NotFoundException(detail="No such hostname")
        if data.pattern not in suggested_patterns(host.hostname):
            error = f"{data.pattern} doesn't cover {host.hostname}"
        elif await db.scalar(
            select(HostPattern).where(HostPattern.pattern == data.pattern)
        ):
            error = f"{data.pattern} is already claimed by a project"
        else:
            project.host_patterns.append(HostPattern(pattern=data.pattern))
            await db.delete(host)
            return Redirect(path=f"/projects/{project.id}/settings/")
        return await unclaimed_page(user, sidebar, host_repo, error, status_code=400)

    @post("/unclaimed/{host_id:uuid}/dismiss/", guards=[staff_guard])
    @inject
    async def dismiss(
        self, host_id: FromPath[UUID], db: FromDishka[AsyncSession]
    ) -> Redirect:
        """Forget a hostname; it comes back if it sends hits again."""
        await db.execute(delete(UnclaimedHost).where(UnclaimedHost.id == host_id))
        return Redirect(path="/projects/unclaimed/")

    @get("/{project_id:uuid}/", dependencies=REPORT_QUERY)
    @inject
    async def report(
        self,
        project_id: FromPath[UUID],
        sidebar: FromDishka[Sidebar],
        request: Request,
        user: FromDishka[User],
        project_repo: FromDishka[AsyncProjectRepository],
        stats_service: FromDishka[AsyncStatsService],
        report_query: NamedDependency[ReportQuery],
    ) -> Template | Redirect:
        """The project's figures over a range; see `report_page`. Its
        viewers see it too, without the owner's links."""
        project = await get_readable_project(project_repo, project_id, user)
        page = await report_page(
            request,
            project,
            ZoneInfo(user.timezone),
            stats_service,
            report_query,
        )
        if isinstance(page, Redirect):
            return page
        context = {
            "user": user,
            "sidebar": sidebar,
            "read_only": project.owner_id != user.id,
            "starred": await project_repo.session.scalar(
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
        project_repo: FromDishka[AsyncProjectRepository],
        stats_service: FromDishka[AsyncStatsService],
        details_query: NamedDependency[DetailsQuery],
    ) -> Template:
        """One of the report's tables in full; see `details_page`."""
        project = await get_readable_project(project_repo, project_id, user)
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

    @post("/{project_id:uuid}/share/")
    @inject
    async def share(
        self,
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
        data: Annotated[ShareForm, FormBody],
    ) -> Redirect:
        """A new secret link to the project's report."""
        db.add(
            ShareLink(
                project_id=project.id,
                token=secrets.token_urlsafe(16),
                label=data.label.strip()[:100],
            )
        )
        return Redirect(path=f"/projects/{project.id}/settings/#sharing")

    @post("/{project_id:uuid}/star")
    @inject
    async def star(
        self,
        project_id: FromPath[UUID],
        user: FromDishka[User],
        project_repo: FromDishka[AsyncProjectRepository],
        db: FromDishka[AsyncSession],
        data: Annotated[StarForm, FormBody],
    ) -> Redirect:
        """Star the project for oneself, or take the star off; then back to
        its page, as it was. Starred projects come first on the overview."""
        project = await get_readable_project(project_repo, project_id, user)
        star = await db.scalar(
            select(ProjectStar).where(
                ProjectStar.user_id == user.id, ProjectStar.project_id == project.id
            )
        )
        if star is None:
            db.add(ProjectStar(user_id=user.id, project_id=project.id))
        else:
            await db.delete(star)
        # Only back to the project's page: a form's target is no open redirect.
        page = f"/projects/{project.id}/"
        return Redirect(path=data.next if data.next.startswith(page) else page)

    @post("/{project_id:uuid}/viewers/")
    @inject
    async def add_viewer(
        self,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
        data: Annotated[ViewerForm, FormBody],
    ) -> Redirect | Template:
        """Let someone with an account read the project's report."""
        settings = f"/projects/{project.id}/settings/"
        email = normalize_email(data.email)
        viewer = await db.scalar(select(User).where(User.email == email))
        if viewer is None:
            error = (
                f"No account uses {email}: an administrator creates it, "
                "under Administration > Users."
            )
            return await settings_page(
                db, user, sidebar, project, project_form(project),
                viewer_error=error, status_code=400,
            )  # fmt: skip
        if viewer.id != user.id and not await db.scalar(
            select(ProjectViewer.id).where(
                ProjectViewer.project_id == project.id,
                ProjectViewer.user_id == viewer.id,
            )
        ):
            db.add(ProjectViewer(project_id=project.id, user_id=viewer.id))
        return Redirect(path=settings + "#access")

    @post("/{project_id:uuid}/viewers/{viewer_id:uuid}/delete")
    @inject
    async def remove_viewer(
        self,
        viewer_id: FromPath[UUID],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
    ) -> Redirect:
        """Take back someone's access to the report."""
        await db.execute(
            delete(ProjectViewer).where(
                ProjectViewer.id == viewer_id, ProjectViewer.project_id == project.id
            )
        )
        return Redirect(path=f"/projects/{project.id}/settings/#access")

    @post("/{project_id:uuid}/share/{link_id:uuid}/delete")
    @inject
    async def unshare(
        self,
        link_id: FromPath[UUID],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
    ) -> Redirect:
        """Revoke a link: whoever has it sees nothing from now on."""
        await db.execute(
            delete(ShareLink).where(
                ShareLink.id == link_id, ShareLink.project_id == project.id
            )
        )
        return Redirect(path=f"/projects/{project.id}/settings/#sharing")

    @get("/{project_id:uuid}/filtering/")
    @inject
    async def filtering(
        self,
        sidebar: FromDishka[Sidebar],
        user: FromDishka[User],
        project: FromDishka[Project],
        stats_service: FromDishka[AsyncStatsService],
        range_key: RangeKey = "",
        start: FromQuery[str] = "",
        end: FromQuery[str] = "",
        # A count, as text: Litestar doesn't see `FromQuery` through `int | None`.
        reapplied: FromQuery[str] = "",
        left_out: FromQuery[str] = "",
        everywhere: FromQuery[str] = "",
        spam: FromQuery[str] = "",
    ) -> Template:
        """Visits left out of the reports, by reason, with a sample.
        `reapplied` is how many visits re-applying the rules just changed;
        `left_out`, the network just left out (`everywhere`: of every project);
        `spam`, the referrer just added to the spam list."""
        now = stats_service.now
        tz = ZoneInfo(user.timezone)
        choice = await choose_range(
            stats_service.session, [project], range_key, tz, now, start, end
        )
        report = await stats_service.get_filtering(project, choice.period)
        context = {
            "user": user,
            "sidebar": sidebar,
            "project": project,
            "report": report,
            "reapplied": int(reapplied) if reapplied.isdigit() else None,
            "network_left_out": left_out if re.fullmatch(r"AS\d+", left_out) else "",
            "everywhere": bool(everywhere),
            "spam_added": spam if re.fullmatch(r"[a-z0-9.-]+", spam) else "",
            "looks_like_hosting": looks_like_hosting,
            **range_context(choice, now, start, end),
        }
        return Template("projects/filtering.html", context=context)

    @post("/{project_id:uuid}/filtering/reapply/")
    @inject
    async def reapply(
        self,
        user: FromDishka[User],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
        data: Annotated[RangeForm, FormBody],
    ) -> Redirect:
        """Classify again the visits started since the displayed period's
        start, with today's rules (network, country and referrer)."""
        return await back_after_reapplying(db, user, project, data)

    @post("/{project_id:uuid}/filtering/networks/")
    @inject
    async def leave_out_network(
        self,
        user: FromDishka[User],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
        data: Annotated[LeaveOutForm, FormBody],
    ) -> Redirect:
        """Leave a hosting network out of this project's reports or, for an
        administrator, of every project's; then re-apply the rules to the
        displayed period, so that the page shows the result."""
        try:
            asn = parse_asn(data.asn)
        except FormError as e:
            raise ClientException(detail=str(e)) from e
        if data.everywhere:
            if not user.is_superuser:
                raise PermissionDeniedException(detail="For administrators only")
            await add_hosting_network(db, asn, data.org)
        else:
            project.excluded_asns = parse_asns(f"{project.excluded_asns}, {asn}")
        await db.flush()
        params = {"left_out": f"AS{asn}"}
        if data.everywhere:
            params["everywhere"] = "1"
        return await back_after_reapplying(db, user, project, data, **params)

    @post("/{project_id:uuid}/filtering/referrers/", guards=[superuser_guard])
    @inject
    async def mark_spam(
        self,
        user: FromDishka[User],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
        data: Annotated[SpamForm, FormBody],
    ) -> Redirect:
        """Add a referrer to the instance's spam list, which leaves it out of
        every project's reports; then re-apply the rules to the displayed
        period, so that the page shows the result."""
        try:
            domain = parse_domain(data.domain)
        except FormError as e:
            raise ClientException(detail=str(e)) from e
        await add_spam_referrer(db, domain)
        await db.flush()
        return await back_after_reapplying(db, user, project, data, spam=domain)

    @get("/{project_id:uuid}/settings/")
    @inject
    async def settings_form(
        self,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
    ) -> Template:
        return await settings_page(db, user, sidebar, project, project_form(project))

    @post("/{project_id:uuid}/settings/")
    @inject
    async def update_settings(
        self,
        sidebar: FromDishka[Sidebar],
        user: FromDishka[User],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
        icons: FromDishka[IconFetcher],
        data: Annotated[ProjectForm, FormBody],
    ) -> Redirect | Template:
        hostnames = [p.pattern for p in project.host_patterns]
        try:
            await apply_form(db, project, data)
        except FormError as e:
            return await settings_page(
                db, user, sidebar, project, data, error=str(e), status_code=400
            )
        if [p.pattern for p in project.host_patterns] != hostnames:
            await icons.refresh(project)
        return Redirect(path=f"/projects/{project.id}/")

    @get("/{project_id:uuid}/icon/{version:str}")
    @inject
    async def icon(
        self,
        project_id: FromPath[UUID],
        user: FromDishka[User],
        project_repo: FromDishka[AsyncProjectRepository],
        db: FromDishka[AsyncSession],
    ) -> Response[bytes]:
        """The project's icon, for whoever reads its report (viewers see it
        in their menu). Its URL names its version, so it is kept for good;
        it never runs as a page, even an SVG opened on its own."""
        project = await get_readable_project(project_repo, project_id, user)
        content = await db.scalar(select(Project.icon).where(Project.id == project.id))
        if not content:
            raise NotFoundException(detail="This project has no icon")
        return Response(
            content,
            media_type=project.icon_type,
            headers={
                "cache-control": "private, max-age=31536000, immutable",
                "content-security-policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
            },
        )

    @post("/{project_id:uuid}/icon/")
    @inject
    async def upload_icon(
        self,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
        data: Annotated[UploadFile, Body(media_type=RequestEncodingType.MULTI_PART)],
    ) -> Redirect | Template:
        """Replace the project's icon with an image of the owner's."""
        settings = f"/projects/{project.id}/settings/"
        try:
            icon = as_icon(await data.read(MAX_ICON_BYTES + 1))
        except IconError as e:
            return await settings_page(
                db, user, sidebar, project, project_form(project),
                icon_error=str(e), status_code=400,
            )  # fmt: skip
        set_icon(project, icon, uploaded=True)
        return Redirect(path=settings)

    @post("/{project_id:uuid}/icon/fetch/")
    @inject
    async def fetch_icon(
        self, project: FromDishka[Project], icons: FromDishka[IconFetcher]
    ) -> Redirect:
        """Go back to the site's favicon, fetched again."""
        project.icon_uploaded = False
        await icons.refresh(project)
        return Redirect(path=f"/projects/{project.id}/settings/")

    @post("/{project_id:uuid}/archive/")
    @inject
    async def archive(self, project: FromDishka[Project]) -> Redirect:
        """Stop recording the project's hits, and keep its data."""
        project.status = StatusEnum.ARCHIVED
        return Redirect(path=f"/projects/{project.id}/settings/")

    @post("/{project_id:uuid}/restore/")
    @inject
    async def restore(self, project: FromDishka[Project]) -> Redirect:
        """Record the project's hits again."""
        project.status = StatusEnum.ACTIVE
        return Redirect(path=f"/projects/{project.id}/settings/")

    @post("/{project_id:uuid}/delete/")
    @inject
    async def delete(
        self, project: FromDishka[Project], db: FromDishka[AsyncSession]
    ) -> Redirect:
        await delete_project(db, project)
        return Redirect(path="/projects/")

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
