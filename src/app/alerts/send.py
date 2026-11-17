"""Sending alerts: the bell's problems, once each when they appear, and the
liveness incidents, to each project's webhook and, if its owner asks, by
email. Run by the background jobs (app.worker)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

import httpx
from sqlalchemy import delete, or_, select

from app.accounts.models import User
from app.alerts.models import Channel, PostedAlert
from app.mail import message as mail_message, send as send_mail
from app.projects.models import Project, StatusEnum
from app.reporting.attention import WATCHED, Problem, project_problems
from app.reporting.periods import Period
from app.reporting.stats import UTC_ZONE
from app.text import lasted, when

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.config import Settings
    from app.liveness.checks import Change
    from app.reporting.stats import AsyncStatsService

log = logging.getLogger(__name__)

# The longest error kept from a failed post (Project.webhook_error).
MAX_ERROR = 300


@dataclass(frozen=True)
class Alert:
    """What a project's channels get: a subject (an email's) and a text."""

    subject: str
    text: str


@dataclass(frozen=True)
class Sender:
    """Where alerts go: the webhooks over `client`, the mail as `settings`
    say, and their links to `settings.public_url`."""

    client: httpx.AsyncClient
    settings: Settings
    now: datetime

    def link(self, project: Project) -> str:
        url = self.settings.public_url
        return f" {url.rstrip('/')}/projects/{project.id}/" if url else ""

    def channels(self, project: Project) -> list[Channel]:
        found = [Channel.WEBHOOK] if project.webhook_url else []
        if project.email_alerts and self.settings.sends_mail:
            found.append(Channel.EMAIL)
        return found

    async def deliver(
        self, channel: Channel, project: Project, owner: User, alert: Alert
    ) -> bool:
        """Send an alert on one channel; whether it went. A webhook's failure
        is kept in the project's settings; both go to the log."""
        try:
            if channel is Channel.WEBHOOK:
                await post(self.client, project.webhook_url, alert.text)
            else:
                mail = mail_message(
                    self.settings, owner.email, alert.subject, alert.text
                )
                await send_mail(self.settings, mail)
        except httpx.HTTPError as e:
            log.warning("webhook of %s failed: %s", project.name, e)
            project.webhook_error = (str(e) or type(e).__name__)[:MAX_ERROR]
            project.webhook_failed_at = self.now
            return False
        except OSError as e:  # smtplib's errors, and the relay unreachable
            log.warning("mail to %s failed: %s", owner.email, e)
            return False
        if channel is Channel.WEBHOOK:
            project.webhook_error = ""
        log.info("alert by %s: %s", channel.value, alert.subject)
        return True


def problem_alert(project: Project, problem: Problem, link: str) -> Alert:
    """What the channels say of a problem: the project, the problem, and a
    link to the report when the app knows its address."""
    return Alert(
        subject=f"{project.name}: {problem.title}",
        text=f"{project.name}: {problem.title}. {problem.detail}.{link}",
    )


def incident_alert(change: Change, tz: str, link: str) -> Alert:
    """What the channels say of a site going down, or coming back."""
    host, incident = change.site.hostname, change.incident
    if change.opened:
        subject = f"{host} is down"
        text = (
            f"{host} is down since {when(incident.started_at, tz)}: {incident.reason}."
        )
    else:
        assert incident.ended_at is not None  # closed: it has an end
        subject = f"{host} is back up"
        text = f"{host} is back up, after {lasted(incident.ended_at - incident.started_at)}."
    return Alert(subject=subject, text=text + link)


async def post(client: httpx.AsyncClient, url: str, text: str) -> None:
    """Post a message as Slack and Mattermost read it; HTTPError if the
    webhook refuses it or can't be reached."""
    response = await client.post(url, json={"text": text})
    response.raise_for_status()


async def send_alerts(stats: AsyncStatsService, sender: Sender) -> None:
    """Send each active project's new problems on its channels, judged over
    the last WATCHED as the bell judges them, and forget those gone. What a
    channel failed to send is tried again next time."""
    db, now = stats.session, stats.now
    projects = [
        project
        for project in await db.scalars(
            select(Project).where(
                Project.status == StatusEnum.ACTIVE,
                or_(Project.webhook_url != "", Project.email_alerts),
            )
        )
        if sender.channels(project)
    ]
    if not projects:
        return
    ids = [project.id for project in projects]
    overview = await stats.get_overview(projects, Period(now - WATCHED, now), UTC_ZONE)
    owners = {
        user.id: user
        for user in await db.scalars(
            select(User).where(User.id.in_({p.owner_id for p in projects}))
        )
    }
    sent = set(
        (
            await db.execute(
                select(
                    PostedAlert.project_id, PostedAlert.kind, PostedAlert.channel
                ).where(PostedAlert.project_id.in_(ids))
            )
        )
        .tuples()
        .all()
    )
    for project in projects:
        owner = owners[project.owner_id]
        problems = project_problems(overview[project.id], now, owner.timezone)
        await db.execute(
            delete(PostedAlert).where(
                PostedAlert.project_id == project.id,
                PostedAlert.kind.not_in([problem.kind for problem in problems]),
            )
        )
        for problem in problems:
            alert = problem_alert(project, problem, sender.link(project))
            for channel in sender.channels(project):
                if (project.id, problem.kind, channel) in sent:
                    continue
                if await sender.deliver(channel, project, owner, alert):
                    db.add(
                        PostedAlert(
                            project_id=project.id, kind=problem.kind, channel=channel
                        )
                    )


async def send_incidents(
    db: AsyncSession, sender: Sender, changes: list[Change]
) -> None:
    """Send each incident opened or closed on its project's channels, once:
    a change that fails to go is not tried again."""
    for change in changes:
        project = await db.get_one(Project, change.site.project_id)
        owner = await db.get_one(User, project.owner_id)
        alert = incident_alert(change, owner.timezone, sender.link(project))
        for channel in sender.channels(project):
            await sender.deliver(channel, project, owner, alert)
