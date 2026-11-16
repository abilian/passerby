"""Posting the bell's problems to each project's webhook: once each, when it
appears. Run by the worker (`abilian-analytics worker`)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import httpx
from sqlalchemy import delete, select

from app.accounts.models import User
from app.alerts.models import PostedAlert
from app.projects.models import Project, StatusEnum
from app.reporting.attention import WATCHED, Problem, project_problems
from app.reporting.periods import Period
from app.reporting.stats import UTC_ZONE

if TYPE_CHECKING:
    from app.reporting.stats import AsyncStatsService

# The longest error kept from a failed post (Project.webhook_error).
MAX_ERROR = 300


def message(project: Project, problem: Problem, public_url: str) -> str:
    """What a chat shows: the project, the problem, and a link to the report
    when the app knows its address."""
    text = f"{project.name}: {problem.title}. {problem.detail}."
    if public_url:
        text += f" {public_url.rstrip('/')}/projects/{project.id}/"
    return text


async def post(client: httpx.AsyncClient, url: str, text: str) -> None:
    """Post a message as Slack and Mattermost read it; HTTPError if the
    webhook refuses it or can't be reached."""
    response = await client.post(url, json={"text": text})
    response.raise_for_status()


async def send_alerts(
    stats: AsyncStatsService, client: httpx.AsyncClient, public_url: str
) -> None:
    """Post each active project's new problems to its webhook, judged over
    the last WATCHED as the bell judges them, and forget those gone. A
    project whose webhook fails keeps the error in its settings, and its
    problems are tried again next time."""
    db, now = stats.session, stats.now
    projects = list(
        await db.scalars(
            select(Project).where(
                Project.status == StatusEnum.ACTIVE, Project.webhook_url != ""
            )
        )
    )
    if not projects:
        return
    ids = [project.id for project in projects]
    overview = await stats.get_overview(projects, Period(now - WATCHED, now), UTC_ZONE)
    timezones = dict(
        (
            await db.execute(
                select(User.id, User.timezone).where(
                    User.id.in_({p.owner_id for p in projects})
                )
            )
        )
        .tuples()
        .all()
    )
    posted = set(
        (
            await db.execute(
                select(PostedAlert.project_id, PostedAlert.kind).where(
                    PostedAlert.project_id.in_(ids)
                )
            )
        ).tuples()
    )
    for project in projects:
        problems = project_problems(
            overview[project.id], now, timezones[project.owner_id]
        )
        await db.execute(
            delete(PostedAlert).where(
                PostedAlert.project_id == project.id,
                PostedAlert.kind.not_in([problem.kind for problem in problems]),
            )
        )
        for problem in problems:
            if (project.id, problem.kind) in posted:
                continue
            try:
                await post(
                    client, project.webhook_url, message(project, problem, public_url)
                )
            except httpx.HTTPError as e:  # kept for the owner; tried next time
                project.webhook_error = (str(e) or type(e).__name__)[:MAX_ERROR]
                project.webhook_failed_at = now
                break
            project.webhook_error = ""
            db.add(PostedAlert(project_id=project.id, kind=problem.kind))
