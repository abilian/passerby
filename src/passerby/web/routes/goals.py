"""What a project's reports remember: its goals, what they count as a
success; its funnels, the steps it wants visits to take in order; and its
saved segments, sets of filters with a name."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated
from urllib.parse import urlencode
from uuid import UUID  # noqa: TC003 - Litestar reads it at runtime

from dishka.integrations.litestar import FromDishka, inject
from litestar import Controller, post
from litestar.exceptions import ClientException
from litestar.params import FromPath  # noqa: TC002 - Litestar reads it at runtime
from litestar.response import Redirect, Template
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: TC002 - Dishka

from passerby.accounts.models import User  # noqa: TC001 - Dishka
from passerby.projects.models import Project  # noqa: TC001 - Dishka
from passerby.reporting.filters import Filters
from passerby.reporting.models import PREFIX_MARK, Funnel, Goal, GoalKind, Segment
from passerby.web.auth.guards import auth_guard
from passerby.web.forms import FormBody, FormError
from passerby.web.routes.projects import settings_page, settings_url
from passerby.web.routes.tracker import MAX_EVENT_NAME
from passerby.web.ui import Sidebar  # noqa: TC001 - Dishka

MAX_GOALS = 20
MAX_PATH = 255  # Goal.value
MAX_FUNNELS = 10
MIN_STEPS, MAX_STEPS = 2, 6
MAX_FUNNEL_NAME = 100  # Funnel.name
MAX_SEGMENTS = 20
MAX_SEGMENT_NAME = 100  # Segment.name
MAX_FILTER_VALUE = 255


@dataclass
class GoalForm:
    kind: str = GoalKind.PAGE
    value: str = ""


def parse_goal(data: GoalForm) -> tuple[GoalKind, str]:
    """A goal as given in the settings, checked."""
    value = data.value.strip()
    try:
        kind = GoalKind(data.kind)
    except ValueError as e:
        msg = "A goal is a page or an event."
        raise FormError(msg) from e
    if kind is GoalKind.EVENT:
        if not value or len(value) > MAX_EVENT_NAME:
            msg = f"An event's name has 1 to {MAX_EVENT_NAME} characters."
            raise FormError(msg)
        return kind, value
    path = value.removesuffix(PREFIX_MARK)
    if not path.startswith("/") or PREFIX_MARK in path or len(value) > MAX_PATH:
        msg = "A page is a path such as /pricing, or a prefix such as /docs/*."
        raise FormError(msg)
    return kind, value


@dataclass
class FunnelForm:
    name: str = ""
    # One step a line: a page (/pricing), a prefix (/docs/*) or an event.
    steps: str = ""


def parse_funnel(data: FunnelForm) -> tuple[str, list[list[str]]]:
    """A funnel as given in the settings, checked: its name, and its steps
    as [kind, value]. A line starting with / is a page, others events."""
    name = data.name.strip()
    if not name or len(name) > MAX_FUNNEL_NAME:
        msg = f"A funnel's name has 1 to {MAX_FUNNEL_NAME} characters."
        raise FormError(msg)
    lines = [line.strip() for line in data.steps.splitlines() if line.strip()]
    if not MIN_STEPS <= len(lines) <= MAX_STEPS:
        msg = f"A funnel has {MIN_STEPS} to {MAX_STEPS} steps, one a line."
        raise FormError(msg)
    steps = []
    for line in lines:
        kind = GoalKind.PAGE if line.startswith("/") else GoalKind.EVENT
        steps.append([str(kind), parse_goal(GoalForm(kind, line))[1]])
    return name, steps


def parse_segment(form: dict[str, str]) -> tuple[str, dict[str, str]]:
    """A segment as the report's form sends it, checked: its name, and the
    filters in place, the form's other fields."""
    name = form.get("name", "").strip()
    if not name or len(name) > MAX_SEGMENT_NAME:
        msg = f"A segment's name has 1 to {MAX_SEGMENT_NAME} characters."
        raise FormError(msg)
    filters = Filters.from_query(form).active()
    if not filters:
        msg = "A segment saves the filters in place: add one first."
        raise FormError(msg)
    if any(len(value) > MAX_FILTER_VALUE for value in filters.values()):
        msg = f"A filter's value has {MAX_FILTER_VALUE} characters at most."
        raise FormError(msg)
    return name, filters


# The most of each a project has, and what they are called.
ROOM: dict[type[Goal | Funnel | Segment], tuple[int, str]] = {
    Goal: (MAX_GOALS, "goals"),
    Funnel: (MAX_FUNNELS, "funnels"),
    Segment: (MAX_SEGMENTS, "segments"),
}


async def check_room(
    db: AsyncSession, project: Project, model: type[Goal | Funnel | Segment] = Goal
) -> None:
    """Refuse a goal, a funnel or a segment past the most a project has."""
    most, what = ROOM[model]
    count = select(func.count(model.id)).where(model.project_id == project.id)
    if (await db.execute(count)).scalar_one() >= most:
        msg = f"A project has {most} {what} at most."
        raise FormError(msg)


class GoalsController(Controller):
    path = "/projects"
    guards = [auth_guard]  # noqa: RUF012
    include_in_schema = False  # pages, not the API: /docs is the API's

    @post("/{project_id:uuid}/goals/")
    @inject
    async def add_goal(
        self,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
        data: Annotated[GoalForm, FormBody],
    ) -> Redirect | Template:
        """Count a page or an event as a goal; one already counted stays."""
        try:
            kind, value = parse_goal(data)
            await check_room(db, project)
        except FormError as e:
            return await settings_page(
                db, user, sidebar, project, "tracking",
                goal_error=str(e), status_code=400,
            )  # fmt: skip
        if not await db.scalar(
            select(Goal.id).where(
                Goal.project_id == project.id, Goal.kind == kind, Goal.value == value
            )
        ):
            db.add(Goal(project_id=project.id, kind=kind, value=value))
        return Redirect(path=settings_url(project, "tracking") + "#goals")

    @post("/{project_id:uuid}/goals/{goal_id:uuid}/delete")
    @inject
    async def remove_goal(
        self,
        goal_id: FromPath[UUID],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
    ) -> Redirect:
        """Stop counting a goal; the visits stay as they are."""
        await db.execute(
            delete(Goal).where(Goal.id == goal_id, Goal.project_id == project.id)
        )
        return Redirect(path=settings_url(project, "tracking") + "#goals")

    @post("/{project_id:uuid}/funnels/")
    @inject
    async def add_funnel(
        self,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
        data: Annotated[FunnelForm, FormBody],
    ) -> Redirect | Template:
        """Add a funnel: a name, and its steps in order."""
        try:
            name, steps = parse_funnel(data)
            await check_room(db, project, Funnel)
        except FormError as e:
            return await settings_page(
                db, user, sidebar, project, "tracking", funnel_error=str(e),
                funnel_name=data.name, funnel_steps=data.steps, status_code=400,
            )  # fmt: skip
        db.add(Funnel(project_id=project.id, name=name, steps=steps))
        return Redirect(path=settings_url(project, "tracking") + "#funnels")

    @post("/{project_id:uuid}/funnels/{funnel_id:uuid}/delete")
    @inject
    async def remove_funnel(
        self,
        funnel_id: FromPath[UUID],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
    ) -> Redirect:
        """Remove a funnel; the visits stay as they are."""
        await db.execute(
            delete(Funnel).where(
                Funnel.id == funnel_id, Funnel.project_id == project.id
            )
        )
        return Redirect(path=settings_url(project, "tracking") + "#funnels")

    @post("/{project_id:uuid}/segments/")
    @inject
    async def add_segment(
        self,
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
        data: Annotated[dict[str, str], FormBody],
    ) -> Redirect:
        """Save the report's filters in place under a name, and go back to
        the report, filtered. The report's form leaves little to refuse
        (its name is required, and it shows with filters in place): what
        is, is refused plainly."""
        try:
            name, filters = parse_segment(data)
            await check_room(db, project, Segment)
        except FormError as e:
            raise ClientException(detail=str(e)) from e
        db.add(Segment(project_id=project.id, name=name, filters=filters))
        return Redirect(path=f"/projects/{project.id}/?" + urlencode(filters))

    @post("/{project_id:uuid}/segments/{segment_id:uuid}/delete")
    @inject
    async def remove_segment(
        self,
        segment_id: FromPath[UUID],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
    ) -> Redirect:
        """Remove a saved segment."""
        await db.execute(
            delete(Segment).where(
                Segment.id == segment_id, Segment.project_id == project.id
            )
        )
        return Redirect(path=settings_url(project, "tracking") + "#segments")
