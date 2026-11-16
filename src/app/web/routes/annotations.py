"""Notes on a project's chart: what explains a change in its traffic."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID  # noqa: TC003 - Litestar reads it at runtime
from zoneinfo import ZoneInfo

from dishka.integrations.litestar import FromDishka, inject
from litestar import Controller, post
from litestar.exceptions import ClientException
from litestar.params import FromPath  # noqa: TC002 - Litestar reads it at runtime
from litestar.response import Redirect
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: TC002 - Dishka

from app.accounts.models import User  # noqa: TC001 - Dishka
from app.projects.models import Project  # noqa: TC001 - Dishka
from app.reporting.models import MAX_NOTE, Annotation
from app.reporting.periods import EARLIEST_DAY
from app.web.auth.guards import auth_guard
from app.web.forms import FormBody


@dataclass
class NoteForm:
    at: str  # a datetime-local field: the viewer's time, without a zone
    text: str
    next: str = ""  # the report, as it was


@dataclass
class BackForm:
    next: str = ""  # the report, as it was


def parse_note(data: NoteForm, tz: ZoneInfo) -> tuple[datetime, str]:
    """A note's moment, in UTC, and its text; ClientException if either
    isn't one."""
    msg = f"A note needs a date and time, and a text of 1 to {MAX_NOTE} characters."
    text = data.text.strip()
    try:
        local = datetime.fromisoformat(data.at)
    except ValueError as e:
        raise ClientException(msg) from e
    if local.tzinfo or local.date() < EARLIEST_DAY or not 0 < len(text) <= MAX_NOTE:
        raise ClientException(msg)
    return local.replace(tzinfo=tz).astimezone(UTC), text


def back_to(project: Project, next_page: str) -> str:
    """The report the form came from, or the project's: a form's target is
    no open redirect."""
    report = f"/projects/{project.id}/"
    page = next_page if next_page.startswith(report) else report
    return page + "#notes"


class AnnotationsController(Controller):
    path = "/projects"
    guards = [auth_guard]  # noqa: RUF012
    include_in_schema = False  # pages, not the API: /docs is the API's

    @post("/{project_id:uuid}/annotations/")
    @inject
    async def add_note(
        self,
        user: FromDishka[User],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
        data: Annotated[NoteForm, FormBody],
    ) -> Redirect:
        """Add a note to the project's chart, at a moment of the owner's
        timezone."""
        at, text = parse_note(data, ZoneInfo(user.timezone))
        db.add(Annotation(project_id=project.id, at=at, text=text))
        return Redirect(path=back_to(project, data.next))

    @post("/{project_id:uuid}/annotations/{note_id:uuid}/delete")
    @inject
    async def delete_note(
        self,
        note_id: FromPath[UUID],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
        data: Annotated[BackForm, FormBody],
    ) -> Redirect:
        await db.execute(
            delete(Annotation).where(
                Annotation.id == note_id, Annotation.project_id == project.id
            )
        )
        return Redirect(path=back_to(project, data.next))
