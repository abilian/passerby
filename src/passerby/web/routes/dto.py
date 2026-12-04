"""Response types for the JSON API.

Dataclasses rather than bare dicts, so Litestar documents and validates
the response shape instead of emitting an untyped object.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from passerby.reporting.stats import (  # noqa: TC001 - Litestar reads them at runtime
    Report,
    Summary,
)

if TYPE_CHECKING:
    from passerby.accounts.models import User
    from passerby.projects.models import Project
    from passerby.tracking.models import Event, Visit


@dataclass
class Pagination:
    """Offset pagination metadata."""

    limit: int
    offset: int
    total: int
    has_next: bool

    @classmethod
    def build(cls, limit: int, offset: int, total: int) -> Pagination:
        return cls(
            limit=limit, offset=offset, total=total, has_next=offset + limit < total
        )


@dataclass
class UserRead:
    """Public view of a user."""

    id: str
    email: str
    username: str
    is_staff: bool
    is_superuser: bool

    @classmethod
    def from_model(cls, user: User) -> UserRead:
        return cls(
            id=str(user.id),
            email=user.email,
            username=user.username,
            is_staff=user.is_staff,
            is_superuser=user.is_superuser,
        )


@dataclass
class ProjectRead:
    """A project and the host patterns it claims."""

    id: str
    name: str
    status: str
    host_patterns: list[str]

    @classmethod
    def from_model(cls, project: Project) -> ProjectRead:
        return cls(
            id=str(project.id),
            name=project.name,
            status=project.status.value,
            host_patterns=[p.pattern for p in project.host_patterns],
        )


@dataclass
class ProjectSummary:
    """A project plus its headline figures, as returned by the list endpoint."""

    project: ProjectRead
    stats: Summary


@dataclass
class VisitRead:
    id: str
    started_at: str
    last_seen_at: str
    country: str
    browser: str
    os: str
    device_type: str
    is_bounce: bool
    excluded_reason: str | None

    @classmethod
    def from_model(cls, visit: Visit) -> VisitRead:
        return cls(
            id=str(visit.id),
            started_at=visit.started_at.isoformat(),
            last_seen_at=visit.last_seen_at.isoformat(),
            country=visit.country,
            browser=visit.browser,
            os=visit.os,
            device_type=visit.device_type,
            is_bounce=visit.is_bounce,
            excluded_reason=(
                visit.excluded_reason.value if visit.excluded_reason else None
            ),
        )


@dataclass
class EventRead:
    id: str
    visit_id: str
    type: str
    occurred_at: str
    path: str
    referrer: str
    load_time: float | None
    # A custom event's name and properties; empty for a page view.
    name: str
    properties: dict[str, str]

    @classmethod
    def from_model(cls, event: Event) -> EventRead:
        return cls(
            id=str(event.id),
            visit_id=str(event.visit_id),
            type=event.type.value,
            name=event.name,
            properties=event.properties or {},
            occurred_at=event.occurred_at.isoformat(),
            path=event.path,
            referrer=event.referrer,
            load_time=event.load_time,
        )


@dataclass
class ProjectListResponse:
    projects: list[ProjectSummary]


@dataclass
class StatsResponse:
    project: ProjectRead
    start: str
    end: str
    stats: Report


@dataclass
class VisitListResponse:
    project_id: str
    visits: list[VisitRead]
    pagination: Pagination


@dataclass
class EventListResponse:
    project_id: str
    events: list[EventRead]
    pagination: Pagination


@dataclass
class NoteWrite:
    """A note to add to a project's chart; `at`, an ISO datetime, or now."""

    text: str
    at: str = ""


@dataclass
class EventWrite:
    """A page view, or an event if `name` is given, that a server sends for
    one of its visitors: what their browser sent it."""

    url: str
    ip: str
    user_agent: str
    # Without it, the visit is taken for a robot's, as browsers send one.
    accept_language: str = ""
    referrer: str = ""
    name: str = ""
    props: dict[str, Any] = field(default_factory=dict)
    # The visitor asked not to be tracked: DNT or Sec-GPC set.
    dnt: bool = False


@dataclass
class EventResult:
    """What became of an event sent: `recorded`, or why it wasn't (`dnt`,
    `ignored-ip`, `ignored-path`, `inactive`, `invalid`)."""

    outcome: str


@dataclass
class NoteRead:
    id: str
    at: str
    text: str


@dataclass
class ImportResult:
    """What a CSV import did: visits and events imported, and the page views
    skipped, by hostname: of no hostname of the project (`unclaimed`), or
    from when this app or another import recorded the site."""

    visits: int
    events: int
    unclaimed: dict[str, int]
    recorded_before: dict[str, int]
