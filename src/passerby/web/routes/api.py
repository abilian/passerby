"""REST API, authenticated by bearer token."""

from __future__ import annotations

import ipaddress
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated

from advanced_alchemy.filters import LimitOffset
from dishka.integrations.litestar import FromDishka, inject
from litestar import Controller, Request, get, post
from litestar.exceptions import ClientException
from litestar.params import FromPath, FromQuery, JSONBody, Parameter
from litestar.status_codes import HTTP_200_OK, HTTP_201_CREATED, HTTP_202_ACCEPTED
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: TC002 - Dishka

from passerby.accounts.models import User  # noqa: TC001 - Dishka
from passerby.accounts.roles import Permission
from passerby.config import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    Settings,
)
from passerby.db import utcnow
from passerby.imports.base import DumpError
from passerby.imports.csvfile import import_into
from passerby.organizations.access import Access  # noqa: TC001 - Dishka
from passerby.projects.models import (
    Project,
    host_of,
    normalize_hostname,
)
from passerby.reporting.filters import Filters
from passerby.reporting.models import MAX_NOTE, Annotation, Funnel, Goal
from passerby.reporting.periods import EARLIEST_DAY, MAX_PERIOD, Compare, Period
from passerby.reporting.stats import (  # noqa: TC001 - Litestar reads them at runtime
    AsyncStatsService,
    Breakdown,
    Flow,
)
from passerby.tracking.geoip import GeoIP  # noqa: TC001 - Dishka
from passerby.tracking.ingest import Hit, Ingestor, find_project
from passerby.web.auth.api_auth import api_auth_guard, api_write_guard
from passerby.web.pages import table_named
from passerby.web.repositories import (
    NEWEST_EVENTS_FIRST,
    NEWEST_VISITS_FIRST,
    AsyncEventRepository,
    AsyncProjectRepository,
    AsyncVisitRepository,
)
from passerby.web.routes.tracker import (
    MAX_EVENT_NAME,
    event_properties,
    parse_language,
)
from passerby.web.routes.visits import check_visit_log

from .dto import (
    EventListResponse,
    EventRead,
    EventResult,
    EventWrite,
    ImportResult,
    NoteRead,
    NoteWrite,
    Pagination,
    ProjectListResponse,
    ProjectRead,
    ProjectSummary,
    StatsResponse,
    UserRead,
    VisitListResponse,
    VisitRead,
)

PageLimit = Annotated[int, Parameter(ge=1, le=MAX_PAGE_SIZE)]
PageOffset = Annotated[int, Parameter(ge=0)]
DEFAULT_PERIOD = timedelta(days=30)


def _parse_datetime(value: str, field: str) -> datetime | None:
    """Parse an ISO date or datetime, or None if it was not supplied.

    A value without an offset is taken as UTC: stored timestamps are aware,
    and comparing or subtracting a naive one raises TypeError.
    """
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as e:
        raise ClientException(
            detail=f"Invalid {field}: use an ISO date (YYYY-MM-DD) or datetime.",
            status_code=400,
        ) from e
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def requested_period(start: str, end: str, now: datetime) -> Period:
    """The period asked for: `start` and `end` are ISO dates or datetimes
    (UTC unless an offset is given); by default, the last 30 days."""
    end_at = _parse_datetime(end, "end") or now
    start_at = _parse_datetime(start, "start") or end_at - DEFAULT_PERIOD
    if start_at >= end_at:
        raise ClientException(detail="start must be before end", status_code=400)
    if end_at - start_at > MAX_PERIOD:
        raise ClientException(
            detail=f"The period covers at most {MAX_PERIOD.days // 366} years.",
            status_code=400,
        )
    if start_at.date() < EARLIEST_DAY:
        raise ClientException(
            detail=f"Nothing before {EARLIEST_DAY.isoformat()}.", status_code=400
        )
    return Period(start_at, end_at)


def goal_json(goal: Goal) -> dict[str, str]:
    """A goal as the API gives it: what defines it."""
    return {"kind": goal.kind.value, "value": goal.value}


def funnel_json(funnel: Funnel) -> dict[str, object]:
    """A funnel as the API gives it: its name and steps, in order."""
    return {
        "name": funnel.name,
        "steps": [{"kind": kind, "value": value} for kind, value in funnel.steps],
    }


class ApiController(Controller):
    # The version is in the path: a change that breaks clients gets /api/v2.
    path = "/api/v1"
    guards = [api_auth_guard]  # noqa: RUF012
    # The report holds goals and funnels as the pages use them: models.
    type_encoders = {Goal: goal_json, Funnel: funnel_json}  # noqa: RUF012

    @get("/projects")
    @inject
    async def list_projects(
        self,
        user: FromDishka[User],
        access: FromDishka[Access],
        project_repo: FromDishka[AsyncProjectRepository],
        stats_service: FromDishka[AsyncStatsService],
    ) -> ProjectListResponse:
        """The projects the user sets up, with figures for the last 30 days."""
        projects = await project_repo.get_many(
            await access.projects(user, Permission.UPDATE)
        )
        summaries = await stats_service.get_summaries(
            projects, Period.last(DEFAULT_PERIOD, stats_service.now)
        )
        return ProjectListResponse(
            projects=[
                ProjectSummary(ProjectRead.from_model(p), summaries[p.id])
                for p in projects
            ]
        )

    @get("/projects/{project_id:uuid}/stats")
    @inject
    async def get_stats(
        self,
        request: Request,
        project: FromDishka[Project],
        stats_service: FromDishka[AsyncStatsService],
        start: FromQuery[str] = "",
        end: FromQuery[str] = "",
        compare: FromQuery[Compare] = "previous",
    ) -> StatsResponse:
        """Every figure of the report for a period: `start` and `end` are ISO
        dates or datetimes (UTC unless an offset is given); default: last 30
        days. Compared with `compare`: `previous` (the default), `year` or
        `none`. Optional filters, as in the web reports. Goals, funnels,
        engagement and not-found pages are among the figures."""
        period = requested_period(start, end, stats_service.now)
        filters = Filters.from_query(request.query_params)
        stats = await stats_service.get_stats(
            project, period, filters=filters, compare=compare
        )
        return StatsResponse(
            project=ProjectRead.from_model(project),
            start=period.start.isoformat(),
            end=period.end.isoformat(),
            stats=stats,
        )

    @get("/projects/{project_id:uuid}/tables/{table:str}")
    @inject
    async def get_table(
        self,
        request: Request,
        table: FromPath[str],
        project: FromDishka[Project],
        stats_service: FromDishka[AsyncStatsService],
        start: FromQuery[str] = "",
        end: FromQuery[str] = "",
        compare: FromQuery[Compare] = "previous",
        q: FromQuery[str] = "",
        p: Annotated[int, Parameter(ge=1)] = 1,
    ) -> Breakdown:
        """One of the report's tables in full, as its page has it: rows of
        `value`, `count` and `previous` (the compared period's), 100 a page
        (`p`), the most frequent first, those containing `q`; the total of
        all its rows, and whether more follow. Tables: pages, entry-pages,
        exit-pages, engagement, referrers, campaigns, mediums, terms,
        contents, sites, countries, browsers, browser-versions, systems,
        system-versions, devices, screens, languages. Same period, filters
        and `compare` as the stats."""
        return await stats_service.get_breakdown(
            project,
            requested_period(start, end, stats_service.now),
            Filters.from_query(request.query_params),
            table_named(table),
            q.strip(),
            p,
            compare,
        )

    @get("/projects/{project_id:uuid}/flow")
    @inject
    async def get_flow(
        self,
        request: Request,
        project: FromDishka[Project],
        stats_service: FromDishka[AsyncStatsService],
        start: FromQuery[str] = "",
        end: FromQuery[str] = "",
    ) -> Flow:
        """Where the views of a page (`page`, required: a path, or a prefix
        such as /docs/*) came from and went to, within each visit: the 10
        most frequent of each, with their views. Same period and filters as
        the stats."""
        filters = Filters.from_query(request.query_params)
        if not filters.page:
            raise ClientException(detail="page is required", status_code=400)
        period = requested_period(start, end, stats_service.now)
        return await stats_service.get_flow(project, period, filters)

    @get("/projects/{project_id:uuid}/visits")
    @inject
    async def list_visits(
        self,
        project: FromDishka[Project],
        visit_repo: FromDishka[AsyncVisitRepository],
        limit: PageLimit = DEFAULT_PAGE_SIZE,
        offset: PageOffset = 0,
    ) -> VisitListResponse:
        """Visits, most recent first, excluded ones included. None for a
        consent-exempt project (404)."""
        check_visit_log(project)
        # Ordering is required: LIMIT/OFFSET over an unordered query can
        # repeat or skip rows between pages.
        visits, total = await visit_repo.get_many_and_count(
            LimitOffset(limit=limit, offset=offset),
            *NEWEST_VISITS_FIRST,
            project_id=project.id,
        )
        return VisitListResponse(
            project_id=str(project.id),
            visits=[VisitRead.from_model(v) for v in visits],
            pagination=Pagination.build(limit, offset, total),
        )

    @get("/projects/{project_id:uuid}/events")
    @inject
    async def list_events(
        self,
        project: FromDishka[Project],
        event_repo: FromDishka[AsyncEventRepository],
        limit: PageLimit = DEFAULT_PAGE_SIZE,
        offset: PageOffset = 0,
    ) -> EventListResponse:
        """Events, most recent first. None for a consent-exempt project
        (404)."""
        check_visit_log(project)
        events, total = await event_repo.get_many_and_count(
            LimitOffset(limit=limit, offset=offset),
            *NEWEST_EVENTS_FIRST,
            project_id=project.id,
        )
        return EventListResponse(
            project_id=str(project.id),
            events=[EventRead.from_model(e) for e in events],
            pagination=Pagination.build(limit, offset, total),
        )

    @post(
        "/projects/{project_id:uuid}/notes",
        guards=[api_write_guard],
        status_code=HTTP_201_CREATED,
    )
    @inject
    async def add_note(
        self,
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
        data: JSONBody[NoteWrite],
    ) -> NoteRead:
        """A note on the project's chart: a release, a campaign. `at` is an
        ISO datetime, UTC unless an offset is given; default: now. Needs a
        token that writes."""
        text = data.text.strip()
        at = _parse_datetime(data.at, "at") or utcnow()
        if not 0 < len(text) <= MAX_NOTE or at.date() < EARLIEST_DAY:
            raise ClientException(
                detail=f"A note needs a text of 1 to {MAX_NOTE} characters.",
                status_code=400,
            )
        note = Annotation(project_id=project.id, at=at, text=text)
        db.add(note)
        await db.flush()
        return NoteRead(id=str(note.id), at=at.isoformat(), text=text)

    @post(
        "/projects/{project_id:uuid}/events",
        guards=[api_write_guard],
        status_code=HTTP_202_ACCEPTED,
    )
    @inject
    async def send_event(
        self,
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
        settings: FromDishka[Settings],
        geoip: FromDishka[GeoIP],
        data: JSONBody[EventWrite],
    ) -> EventResult:
        """Record a page view, or an event if `name` is given, sent by a
        server for one of its visitors, as the tracker would: `url` on one
        of the project's hostnames, and the visitor's `ip`, `user_agent` and
        `accept_language` as their browser sent them, which count them and
        tell robots apart. `props`: up to 10 short properties of an event.
        `dnt`: the visitor set DNT or Sec-GPC. Needs a token that writes."""
        hostname = normalize_hostname(host_of(data.url))
        owner = await find_project(db, hostname) if hostname else None
        if owner is None or owner.id != project.id:
            raise ClientException(
                detail="url: an address on one of the project's hostnames.",
                status_code=400,
            )
        try:
            ip = ipaddress.ip_address(data.ip)
        except ValueError as e:
            raise ClientException(
                detail="ip: the visitor's IP address.", status_code=400
            ) from e
        if not data.user_agent.strip():
            raise ClientException(
                detail="user_agent: the visitor's User-Agent.", status_code=400
            )
        name = data.name.strip()[:MAX_EVENT_NAME]
        hit = Hit(
            url=data.url,
            referrer=data.referrer,
            event_id=secrets.token_hex(8),
            ip=ip,
            user_agent=data.user_agent,
            accept_language=data.accept_language,
            dnt=data.dnt,
            event_name=name,
            properties=event_properties(data.props) if name else {},
            language=parse_language(data.accept_language.split(",")[0]),
        )
        outcome = await Ingestor(db, settings, geoip).record(hit, utcnow())
        return EventResult(outcome=outcome.value)

    @post(
        "/projects/{project_id:uuid}/hits/import",
        guards=[api_write_guard],
        status_code=HTTP_200_OK,
    )
    @inject
    async def import_hits(
        self,
        request: Request,
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
    ) -> ImportResult:
        """Import a CSV file of page views or daily figures, the request's
        body, gzipped or not, into the project, in place of the last CSV
        import's: the guide's "Importing history" gives its columns. Up to
        10 MB. Needs a token that writes."""
        try:
            report = await import_into(project, db, await request.body())
        except DumpError as e:
            raise ClientException(
                detail=f"Not a CSV file of page views: {e}", status_code=400
            ) from e
        return ImportResult(
            visits=report.visits,
            events=report.events,
            unclaimed=dict(report.unclaimed),
            recorded_before=dict(report.after_cutoff),
        )

    @get("/me")
    @inject
    async def get_current_user(self, user: FromDishka[User]) -> UserRead:
        """The authenticated user."""
        return UserRead.from_model(user)
