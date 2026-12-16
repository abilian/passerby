"""Projects: create, find, configure, archive and delete them; their icons;
the hostnames no project claims yet."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Annotated, Any
from uuid import UUID  # noqa: TC003 - Litestar reads it at runtime

from advanced_alchemy.filters import OrderBy
from dishka.integrations.litestar import FromDishka, inject
from litestar import Controller, Request, Response, get, post
from litestar.datastructures import (
    UploadFile,  # noqa: TC002 - Litestar reads it at runtime
)
from litestar.enums import RequestEncodingType
from litestar.exceptions import NotFoundException, PermissionDeniedException
from litestar.params import Body, FromPath, FromQuery
from litestar.response import Redirect, Template
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: TC002 - Dishka

from passerby.accounts.models import User  # noqa: TC001 - Dishka
from passerby.accounts.roles import Permission
from passerby.alerts.models import PostedAlert, ReportRecipient, ReportSubscription
from passerby.alerts.send import (
    Sender,
    webhook_secret,
)
from passerby.db import utcnow
from passerby.housekeeping.health import exemption_checks, monitoring
from passerby.imports.base import DumpError
from passerby.imports.csvfile import import_into
from passerby.liveness.models import Incident, LivenessCheck
from passerby.liveness.status import (
    INCIDENTS_LISTED,
    incidents_between,
    uptimes,
    watchable,
)
from passerby.organizations.access import Access, guests
from passerby.organizations.members import Members  # noqa: TC001 - Dishka
from passerby.projects.icons import (
    MAX_ICON_BYTES,
    IconError,
    IconFetcher,
    as_icon,
    set_icon,
)
from passerby.projects.models import (
    HostPattern,
    Project,
    ProjectLabel,
    ProjectStar,
    Site,
    StatusEnum,
    UnclaimedHost,
    candidate_patterns,
    host_of,
    normalize_hostname,
    patterns_overlap,
)
from passerby.reporting.models import Annotation, Funnel, Goal, Segment
from passerby.sharing.models import ShareLink
from passerby.tracking.ingest import find_project, get_site
from passerby.tracking.models import Event, Visit
from passerby.web.auth.guards import (
    auth_guard,
    get_project,
    staff_guard,
)
from passerby.web.forms import (
    MAX_WEBHOOK_URL,
    FormBody,
    FormError,
    parse_asns,
    parse_countries,
    parse_labels,
    parse_networks,
    parse_paths,
    parse_patterns,
    parse_retention,
    parse_webhook,
    project_page,
)
from passerby.web.pages import segments_of
from passerby.web.repositories import (
    AsyncUnclaimedHostRepository,  # noqa: TC001 - Dishka
)
from passerby.web.ui import Sidebar, entries

if TYPE_CHECKING:
    from collections.abc import Callable


@dataclass
class GeneralForm:
    """The project's name, hostnames and labels: the ticked ones (a string
    when there is one, as forms are read), and new ones."""

    name: str
    patterns: str = ""
    labels: list[str] | str = field(default_factory=list)
    new_labels: str = ""

    @property
    def ticked(self) -> list[str]:
        return [self.labels] if isinstance(self.labels, str) else self.labels


@dataclass
class PrivacyForm:
    """What is recorded, and kept how long. Checkboxes are absent when
    unticked."""

    respect_dnt: str = ""
    consent_exempt: str = ""
    ignored_ips: str = ""
    ignored_paths: str = ""
    blocked_countries: str = ""
    excluded_asns: str = ""
    retention_days: str = ""


@dataclass
class AlertsForm:
    """Where the project's alerts go."""

    webhook_url: str = ""
    email_alerts: str = ""


@dataclass
class NewProjectForm(PrivacyForm, GeneralForm):
    """A new project: its name and hostnames, its privacy, and which of the
    user's organizations it goes to: their own, without a choice."""

    organization: str = ""


@dataclass
class WatchForm:
    url: str


@dataclass
class AttachForm:
    project_id: UUID
    pattern: str


def suggested_patterns(hostname: str) -> list[str]:
    """Patterns that would claim a hostname: itself, or a wildcard over a
    parent domain (never over a top-level domain alone)."""
    return [
        p for p in candidate_patterns(hostname) if "*" not in p or p.count(".") >= 2
    ]


async def apply_general(db: AsyncSession, project: Project, form: GeneralForm) -> None:
    """Validate the name and hostnames, then copy them onto the project; on
    FormError the project is left as it was."""
    name = form.name.strip()
    if not name:
        msg = "The name is required."
        raise FormError(msg)
    patterns = parse_patterns(form.patterns)
    await refuse_claimed(db, project, patterns)
    project.name = name
    existing = {p.pattern: p for p in project.host_patterns}
    project.host_patterns = [
        existing.get(pattern) or HostPattern(pattern=pattern) for pattern in patterns
    ]


async def refuse_claimed(
    db: AsyncSession, project: Project, patterns: list[str]
) -> None:
    """FormError if another project claims one of the patterns, or if one
    overlaps a pattern of another organization's. The most specific pattern
    takes a hostname's hits: `shop.example.com` would take them from the
    organization claiming `*.example.com`, and the other way around."""
    others = await db.execute(
        select(HostPattern.pattern, Project.organization_id)
        .join(Project)
        .where(HostPattern.project_id != project.id)
    )
    taken: list[str] = []
    overlapping: list[str] = []
    for theirs, organization_id in others.tuples():
        for pattern in patterns:
            if pattern == theirs:
                taken.append(pattern)
            elif organization_id != project.organization_id and patterns_overlap(
                pattern, theirs
            ):
                overlapping.append(pattern)
    if taken:
        msg = f"Already claimed by another project: {', '.join(taken)}"
        raise FormError(msg)
    if overlapping:
        listed = ", ".join(dict.fromkeys(overlapping))
        msg = f"Overlaps what another organization claims: {listed}"
        raise FormError(msg)


def chosen_labels(
    sidebar: Sidebar, form: GeneralForm, project: Project | None = None
) -> list[str]:
    """The labels a form gives a project (a new one: none yet), spelled as
    on the user's other projects."""
    others = [
        p
        for p in (*sidebar.projects, *sidebar.archived)
        if project is None or p.id != project.id
    ]
    return parse_labels([*form.ticked, form.new_labels], sidebar.label_names(others))


async def set_labels(db: AsyncSession, project: Project, labels: list[str]) -> None:
    """Replace the project's labels."""
    await db.execute(delete(ProjectLabel).where(ProjectLabel.project_id == project.id))
    db.add_all(ProjectLabel(project_id=project.id, name=name) for name in labels)


def apply_privacy(project: Project, form: PrivacyForm, *, may_delete: bool) -> None:
    """Validate the privacy settings, then copy them onto the project. Only
    those who may delete the project may shorten its retention: the next
    purge deletes the visits past it."""
    ignored_ips = parse_networks(form.ignored_ips)
    ignored_paths = parse_paths(form.ignored_paths)
    blocked_countries = parse_countries(form.blocked_countries)
    excluded_asns = parse_asns(form.excluded_asns)
    retention_days = parse_retention(form.retention_days)
    kept = project.retention_days
    shorter = retention_days is not None and (kept is None or retention_days < kept)
    if shorter and not may_delete:
        msg = "Only an owner can keep visits for less time: it deletes the older ones."
        raise FormError(msg)
    project.respect_dnt = bool(form.respect_dnt)
    project.consent_exempt = bool(form.consent_exempt)
    project.ignored_ips = ignored_ips
    project.ignored_paths = ignored_paths
    project.blocked_countries = blocked_countries
    project.excluded_asns = excluded_asns
    project.retention_days = retention_days


def apply_alerts(project: Project, form: AlertsForm) -> None:
    """Validate the alerts' channels, then copy them onto the project."""
    webhook_url = parse_webhook(form.webhook_url)
    project.email_alerts = bool(form.email_alerts)
    if webhook_url != project.webhook_url:  # a new address: its old error is moot
        project.webhook_url, project.webhook_error = webhook_url, ""
        project.webhook_secret = webhook_secret() if webhook_url else ""


# The settings' pages, by their address under /settings/ (the first's is
# none), with their titles; and the form of those that have one, filled in
# with the project's settings.
SETTINGS = {
    "": "General",
    "tracking": "Tracking",
    "privacy": "Privacy",
    "monitoring": "Monitoring",
    "alerts": "Alerts",
    "sharing": "Sharing",
}
FORMS: dict[str, Callable[[Project, Sidebar], Any]] = {
    "": lambda p, sidebar: GeneralForm(
        name=p.name,
        patterns="\n".join(h.pattern for h in p.host_patterns),
        labels=sidebar.labels_of(p),
    ),
    "privacy": lambda p, _: PrivacyForm(
        respect_dnt="on" if p.respect_dnt else "",
        consent_exempt="on" if p.consent_exempt else "",
        ignored_ips=p.ignored_ips,
        ignored_paths=p.ignored_paths,
        blocked_countries=p.blocked_countries,
        excluded_asns=p.excluded_asns,
        retention_days=str(p.retention_days or ""),
    ),
    "alerts": lambda p, _: AlertsForm(
        webhook_url=p.webhook_url, email_alerts="on" if p.email_alerts else ""
    ),
}


def settings_url(project: Project, section: str = "") -> str:
    return f"/projects/{project.id}/settings/" + (f"{section}/" if section else "")


def saved(project: Project, section: str) -> Redirect:
    """Back to the settings' page, which says they are saved."""
    return Redirect(path=settings_url(project, section), query_params={"saved": "1"})


async def settings_page(
    db: AsyncSession,
    user: User,
    sidebar: Sidebar,
    project: Project,
    section: str,
    form: Any = None,
    *,
    status_code: int = 200,
    **messages: object,
) -> Template:
    """One page of the project's settings, with its form as given (or as
    saved), and what went wrong or was refused (`error`, `icon_error`,
    `guest_error`, `embed_error` with its `embed_link`, `recipient_error`,
    `goal_error`, `funnel_error`, `import_error`), or done (`import_report`,
    `tried`: the alerts' test)."""
    # ponytail: each page loads what any page shows; a few small queries.
    sites = await project_sites(db, project)
    context = {
        "user": user,
        "sidebar": sidebar,
        "project": project,
        "section": section,
        "sections": SETTINGS,
        "form": form
        or (FORMS[section](project, sidebar) if section in FORMS else None),
        "sites": sites,
        # The watched sites' status, by site.
        "uptimes": {u.site.id: u for u in await uptimes(db, [project.id], utcnow())},
        # Whether the worker checks them at all.
        "monitoring": await monitoring(db, utcnow()),
        # The latest first.
        "incidents": (
            await incidents_between(
                db, project.id, utcnow() - INCIDENTS_LISTED, utcnow()
            )
        )[::-1],
        "exemption": exemption_checks(project, sites),
        "share_links": await share_links(db, project),
        "recipients": list(
            await db.scalars(
                select(ReportRecipient)
                .where(ReportRecipient.project_id == project.id)
                .order_by(ReportRecipient.email)
            )
        ),
        "guests": await guests(db, project),
        "may_delete": await Access(db).may(user, Permission.DELETE, project),
        "goals": list(
            await db.scalars(
                select(Goal)
                .where(Goal.project_id == project.id)
                .order_by(Goal.kind, Goal.value)
            )
        ),
        "funnels": list(
            await db.scalars(
                select(Funnel)
                .where(Funnel.project_id == project.id)
                .order_by(Funnel.name)
            )
        ),
        "segments": await segments_of(db, project),
        **messages,
    }
    return Template(
        f"projects/settings/{section or 'general'}.html",
        context=context,
        status_code=status_code,
    )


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


async def delete_project(db: AsyncSession, members: Members, project: Project) -> None:
    """Delete a project and all its data, children first."""
    # Hits and the liveness checks (passerby.liveness.checks) wait until this
    # commits: a row committed between the deletes would be left without its
    # visit, site or project, or fail the delete of its parent.
    await db.execute(
        select(Project.id).where(Project.id == project.id).with_for_update()
    )
    await members.forget(project)
    # What hangs on the project's sites, before the sites.
    sites = select(Site.id).where(Site.project_id == project.id)
    for checked in (LivenessCheck, Incident):
        await db.execute(delete(checked).where(checked.site_id.in_(sites)))
    for model in (
        Event,
        Visit,
        Site,
        ShareLink,
        ProjectStar,
        ProjectLabel,
        Goal,
        Funnel,
        Segment,
        Annotation,
        PostedAlert,
        ReportSubscription,
        ReportRecipient,
    ):
        await db.execute(delete(model).where(model.project_id == project.id))
    await db.delete(project)


@dataclass
class StarForm:
    next: str = ""  # the project's page, with its range and filters


async def sites_of(db: AsyncSession, projects: list[Project]) -> dict[Any, list[str]]:
    """The hostnames of the projects' sites, by project id."""
    sites = await db.execute(
        select(Site.project_id, Site.hostname).where(
            Site.project_id.in_([p.id for p in projects])
        )
    )
    hostnames: dict[Any, list[str]] = {}
    for project_id, hostname in sites.tuples():
        hostnames.setdefault(project_id, []).append(hostname)
    return hostnames


class ProjectsController(Controller):
    path = "/projects"
    guards = [auth_guard]  # noqa: RUF012
    include_in_schema = False  # pages, not the API: /docs is the API's

    @get("/")
    async def list_projects(self) -> Redirect:
        """The overview lists the projects, the archived ones under
        Archived: this address, once a page of its own, leads there."""
        return Redirect(path="/dashboard/")

    @get("/finder.json")
    @inject
    async def finder(
        self, sidebar: FromDishka[Sidebar], db: FromDishka[AsyncSession]
    ) -> list[dict[str, Any]]:
        """Every project the user can open, for the top bar's quick finder
        (app.js): its menu entry, and the hostnames and labels it is found by."""
        projects = [*sidebar.projects, *sidebar.shared, *sidebar.archived]
        hostnames = await sites_of(db, projects)
        return [
            entry
            | {
                "hosts": sorted(
                    {*(h.pattern for h in p.host_patterns), *hostnames.get(p.id, [])}
                ),
                "labels": sidebar.labels_of(p),
                "archived": not p.is_active,
            }
            for p, entry in zip(projects, entries(projects), strict=True)
        ]

    @get("/search/")
    @inject
    async def search(
        self,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        db: FromDishka[AsyncSession],
        q: FromQuery[str] = "",
    ) -> Template | Redirect:
        """The user's projects whose name, hostnames, sites or labels contain
        the words; straight to the project when only one does."""
        words = q.lower().split()
        projects = [*sidebar.projects, *sidebar.archived]
        hostnames = await sites_of(db, projects)

        def text(project: Project) -> str:
            patterns = [p.pattern for p in project.host_patterns]
            return " ".join(
                [
                    project.name,
                    *patterns,
                    *hostnames.get(project.id, []),
                    *sidebar.labels_of(project),
                ]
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
        self,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        access: FromDishka[Access],
    ) -> Template:
        form = NewProjectForm(name="", respect_dnt="on", consent_exempt="on")
        context = {
            "user": user,
            "sidebar": sidebar,
            "form": form,
            "organizations": await access.organizations(user, Permission.CREATE),
        }
        return Template("projects/create.html", context=context)

    @post("/create/")
    @inject
    async def create(
        self,
        sidebar: FromDishka[Sidebar],
        user: FromDishka[User],
        db: FromDishka[AsyncSession],
        icons: FromDishka[IconFetcher],
        access: FromDishka[Access],
        data: Annotated[NewProjectForm, FormBody],
    ) -> Redirect | Template:
        organizations = await access.organizations(user, Permission.CREATE)
        chosen = [o.id for o in organizations if data.organization in {"", o.id}]
        if not chosen:
            raise PermissionDeniedException(detail="Your role doesn't allow this")
        project = Project(name="", organization_id=chosen[0], host_patterns=[])
        try:
            labels = chosen_labels(sidebar, data)
            apply_privacy(project, data, may_delete=True)  # nothing to delete yet
            await apply_general(db, project, data)
        except FormError as e:
            context = {
                "user": user,
                "sidebar": sidebar,
                "form": data,
                "organizations": organizations,
                "error": str(e),
            }
            return Template("projects/create.html", context=context, status_code=400)
        # Before any write: the fetch takes up to 10 s, and an open write
        # transaction would hold the tracker's writes back meanwhile (SQLite).
        await icons.refresh(project)
        db.add(project)
        await db.flush()
        await set_labels(db, project, labels)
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
        access: FromDishka[Access],
        host_repo: FromDishka[AsyncUnclaimedHostRepository],
        data: Annotated[AttachForm, FormBody],
    ) -> Redirect | Template:
        """Claim the hostname for one of the user's projects."""
        project = await get_project(access, data.project_id, user, Permission.UPDATE)
        host = await db.get(UnclaimedHost, host_id)
        if host is None:
            raise NotFoundException(detail="No such hostname")
        if data.pattern not in suggested_patterns(host.hostname):
            error = f"{data.pattern} doesn't cover {host.hostname}"
        else:
            try:
                await refuse_claimed(db, project, [data.pattern])
            except FormError as e:
                error = str(e)
            else:
                project.host_patterns.append(HostPattern(pattern=data.pattern))
                await db.delete(host)
                return Redirect(path=settings_url(project))
        return await unclaimed_page(user, sidebar, host_repo, error, status_code=400)

    @post("/unclaimed/{host_id:uuid}/dismiss/", guards=[staff_guard])
    @inject
    async def dismiss(
        self, host_id: FromPath[UUID], db: FromDishka[AsyncSession]
    ) -> Redirect:
        """Forget a hostname; it comes back if it sends hits again."""
        await db.execute(delete(UnclaimedHost).where(UnclaimedHost.id == host_id))
        return Redirect(path="/projects/unclaimed/")

    @post("/{project_id:uuid}/star")
    @inject
    async def star(
        self,
        project_id: FromPath[UUID],
        user: FromDishka[User],
        access: FromDishka[Access],
        db: FromDishka[AsyncSession],
        data: Annotated[StarForm, FormBody],
    ) -> Redirect:
        """Star the project for oneself, or take the star off; then back to
        its page, as it was. Starred projects come first on the overview."""
        project = await get_project(access, project_id, user, Permission.READ)
        star = await db.scalar(
            select(ProjectStar).where(
                ProjectStar.user_id == user.id, ProjectStar.project_id == project.id
            )
        )
        if star is None:
            db.add(ProjectStar(user_id=user.id, project_id=project.id))
        else:
            await db.delete(star)
        return Redirect(path=project_page(project, data.next))

    # Static paths: a page with a form shares its path with the form's POST.
    @get([f"/{{project_id:uuid}}/settings/{s}{'/' if s else ''}" for s in SETTINGS])
    @inject
    async def settings_form(
        self,
        request: Request,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
    ) -> Template:
        page = PurePosixPath(request.url.path).name  # "settings" for General's
        section = "" if page == "settings" else page
        return await settings_page(db, user, sidebar, project, section)

    @post("/{project_id:uuid}/settings/")
    @inject
    async def update_general(
        self,
        sidebar: FromDishka[Sidebar],
        user: FromDishka[User],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
        icons: FromDishka[IconFetcher],
        data: Annotated[GeneralForm, FormBody],
    ) -> Redirect | Template:
        hostnames = [p.pattern for p in project.host_patterns]
        try:
            labels = chosen_labels(sidebar, data, project)
            await apply_general(db, project, data)
        except FormError as e:
            return await settings_page(
                db, user, sidebar, project, "", data, error=str(e), status_code=400
            )
        if [p.pattern for p in project.host_patterns] != hostnames:
            await icons.refresh(project)
        await set_labels(db, project, labels)  # last: the fetch holds no write
        return saved(project, "")

    @post("/{project_id:uuid}/settings/privacy/")
    @inject
    async def update_privacy(
        self,
        sidebar: FromDishka[Sidebar],
        user: FromDishka[User],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
        access: FromDishka[Access],
        data: Annotated[PrivacyForm, FormBody],
    ) -> Redirect | Template:
        may_delete = await access.may(user, Permission.DELETE, project)
        try:
            apply_privacy(project, data, may_delete=may_delete)
        except FormError as e:
            return await settings_page(
                db, user, sidebar, project, "privacy", data,
                error=str(e), status_code=400,
            )  # fmt: skip
        return saved(project, "privacy")

    @post("/{project_id:uuid}/settings/alerts/")
    @inject
    async def update_alerts(
        self,
        sidebar: FromDishka[Sidebar],
        user: FromDishka[User],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
        data: Annotated[AlertsForm, FormBody],
    ) -> Redirect | Template:
        try:
            apply_alerts(project, data)
        except FormError as e:
            return await settings_page(
                db, user, sidebar, project, "alerts", data,
                error=str(e), status_code=400,
            )  # fmt: skip
        return saved(project, "alerts")

    @post("/{project_id:uuid}/settings/alerts/test")
    @inject
    async def try_alerts(
        self,
        sidebar: FromDishka[Sidebar],
        user: FromDishka[User],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
        sender: FromDishka[Sender],
    ) -> Template:
        """A test alert on the channels saved: whether each got it."""
        tried = await sender.try_channels(project, user)
        return await settings_page(db, user, sidebar, project, "alerts", tried=tried)

    @get("/{project_id:uuid}/icon/{version:str}")
    @inject
    async def icon(
        self,
        project_id: FromPath[UUID],
        user: FromDishka[User],
        access: FromDishka[Access],
        db: FromDishka[AsyncSession],
    ) -> Response[bytes]:
        """The project's icon, for whoever reads its report (viewers see it
        in their menu). Its URL names its version, so it is kept for good;
        it never runs as a page, even an SVG opened on its own."""
        project = await get_project(access, project_id, user, Permission.READ)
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
        """Replace the project's icon with an uploaded image."""
        try:
            icon = as_icon(await data.read(MAX_ICON_BYTES + 1))
        except IconError as e:
            return await settings_page(
                db, user, sidebar, project, "", icon_error=str(e), status_code=400
            )
        set_icon(project, icon, uploaded=True)
        return Redirect(path=settings_url(project))

    @post("/{project_id:uuid}/import/")
    @inject
    async def import_csv(
        self,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
        data: Annotated[UploadFile, Body(media_type=RequestEncodingType.MULTI_PART)],
    ) -> Template:
        """Import a CSV file's page views into this project alone
        (passerby.imports.csvfile), in place of the last file's."""
        # ponytail: imported in the request, under its size limit; a job if
        # files outgrow it.
        report, error = None, ""
        try:
            report = await import_into(project, db, await data.read())
        except DumpError as e:
            error = f"Not a CSV file of page views: {e}."
        return await settings_page(
            db, user, sidebar, project, "",
            import_report=report, import_error=error,
            status_code=400 if error else 200,
        )  # fmt: skip

    @post("/{project_id:uuid}/icon/fetch/")
    @inject
    async def fetch_icon(
        self, project: FromDishka[Project], icons: FromDishka[IconFetcher]
    ) -> Redirect:
        """Go back to the site's favicon, fetched again."""
        project.icon_uploaded = False
        await icons.refresh(project)
        return Redirect(path=settings_url(project))

    @post("/{project_id:uuid}/archive/")
    @inject
    async def archive(self, project: FromDishka[Project]) -> Redirect:
        """Stop recording the project's hits, and keep its data."""
        project.status = StatusEnum.ARCHIVED
        return Redirect(path=settings_url(project))

    @post("/{project_id:uuid}/restore/")
    @inject
    async def restore(self, project: FromDishka[Project]) -> Redirect:
        """Record the project's hits again."""
        project.status = StatusEnum.ACTIVE
        return Redirect(path=settings_url(project))

    @post("/{project_id:uuid}/sites/{site_id:uuid}/archive/")
    @inject
    async def archive_site(
        self,
        site_id: FromPath[UUID],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
    ) -> Redirect:
        """Stop recording a site's hits; its history stays in the reports."""
        await db.execute(
            update(Site)
            .where(Site.id == site_id, Site.project_id == project.id)
            .values(archived_at=utcnow())
        )
        return Redirect(path=settings_url(project) + "#sites")

    @post("/{project_id:uuid}/sites/{site_id:uuid}/restore/")
    @inject
    async def restore_site(
        self,
        site_id: FromPath[UUID],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
    ) -> Redirect:
        """Record a site's hits again."""
        await db.execute(
            update(Site)
            .where(Site.id == site_id, Site.project_id == project.id)
            .values(archived_at=None)
        )
        return Redirect(path=settings_url(project) + "#sites")

    @post("/{project_id:uuid}/sites/{site_id:uuid}/watch/")
    @inject
    async def watch_site(
        self,
        site_id: FromPath[UUID],
        project: FromDishka[Project],
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        db: FromDishka[AsyncSession],
        data: Annotated[WatchForm, FormBody],
    ) -> Redirect | Template:
        """Check that the site answers, every few minutes, at an address of
        its own."""
        site = await db.scalar(
            select(Site).where(Site.id == site_id, Site.project_id == project.id)
        )
        if site is None:
            raise NotFoundException
        url = data.url.strip()
        if not watchable(url, site.hostname) or len(url) > MAX_WEBHOOK_URL:
            return await settings_page(
                db, user, sidebar, project, "monitoring", status_code=400,
                error=f"Give an http or https address on {site.hostname}.",
            )  # fmt: skip
        site.liveness_url = url
        return Redirect(path=settings_url(project, "monitoring"))

    @post("/{project_id:uuid}/monitor/")
    @inject
    async def monitor(
        self,
        project: FromDishka[Project],
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        db: FromDishka[AsyncSession],
        data: Annotated[WatchForm, FormBody],
    ) -> Redirect | Template:
        """Check an address of one of the project's hostnames, its site
        created if no hit made it yet: a site without the snippet."""
        url = data.url.strip()
        hostname = normalize_hostname(host_of(url))
        owner = await find_project(db, hostname) if hostname else None
        if (
            owner is None
            or owner.id != project.id
            or not watchable(url, hostname)
            or len(url) > MAX_WEBHOOK_URL
        ):
            return await settings_page(
                db, user, sidebar, project, "monitoring", status_code=400,
                error="Give an http or https address on one of the project's hostnames.",
            )  # fmt: skip
        site = await get_site(db, project, hostname)
        if site.archived_at is not None:
            return await settings_page(
                db, user, sidebar, project, "monitoring", status_code=400,
                error=f"{hostname} is archived: restore it on the General page first.",
            )  # fmt: skip
        site.liveness_url = url
        return Redirect(path=settings_url(project, "monitoring"))

    @post("/{project_id:uuid}/sites/{site_id:uuid}/unwatch/")
    @inject
    async def unwatch_site(
        self,
        site_id: FromPath[UUID],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
    ) -> Redirect:
        """Stop checking the site; its incidents stay."""
        await db.execute(
            update(Site)
            .where(Site.id == site_id, Site.project_id == project.id)
            .values(liveness_url="")
        )
        return Redirect(path=settings_url(project, "monitoring"))

    @post("/{project_id:uuid}/delete/")
    @inject
    async def delete(
        self,
        project_id: FromPath[UUID],
        user: FromDishka[User],
        access: FromDishka[Access],
        members: FromDishka[Members],
        db: FromDishka[AsyncSession],
    ) -> Redirect:
        project = await get_project(access, project_id, user, Permission.DELETE)
        await delete_project(db, members, project)
        return Redirect(path="/dashboard/")
