"""A project's goals: what its reports count as a success."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated
from uuid import UUID  # noqa: TC003 - Litestar reads it at runtime

from dishka.integrations.litestar import FromDishka, inject
from litestar import Controller, post
from litestar.params import FromPath  # noqa: TC002 - Litestar reads it at runtime
from litestar.response import Redirect, Template
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: TC002 - Dishka

from app.accounts.models import User  # noqa: TC001 - Dishka
from app.projects.models import Project  # noqa: TC001 - Dishka
from app.reporting.models import PREFIX_MARK, Goal, GoalKind
from app.web.auth.guards import auth_guard
from app.web.forms import FormBody, FormError
from app.web.routes.projects import project_form, settings_page
from app.web.routes.tracker import MAX_EVENT_NAME
from app.web.ui import Sidebar  # noqa: TC001 - Dishka

MAX_GOALS = 20
MAX_PATH = 255  # Goal.value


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


async def check_room(db: AsyncSession, project: Project) -> None:
    """Refuse a goal past MAX_GOALS."""
    count = select(func.count(Goal.id)).where(Goal.project_id == project.id)
    if (await db.execute(count)).scalar_one() >= MAX_GOALS:
        msg = f"A project has {MAX_GOALS} goals at most."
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
                db, user, sidebar, project, project_form(project),
                goal_error=str(e), status_code=400,
            )  # fmt: skip
        if not await db.scalar(
            select(Goal.id).where(
                Goal.project_id == project.id, Goal.kind == kind, Goal.value == value
            )
        ):
            db.add(Goal(project_id=project.id, kind=kind, value=value))
        return Redirect(path=f"/projects/{project.id}/settings/#goals")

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
        return Redirect(path=f"/projects/{project.id}/settings/#goals")
