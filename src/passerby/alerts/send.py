"""Sending alerts: the bell's problems, once each when they appear, and the
liveness incidents, to each project's webhook and, if its settings say so, to
its owners and editors by email. Run by the background jobs (passerby.worker)."""

from __future__ import annotations

import base64
import hmac
import json
import logging
import secrets
from dataclasses import dataclass
from hashlib import sha256
from typing import TYPE_CHECKING, Any, NewType
from uuid import uuid4

import httpx
from sqlalchemy import delete, or_, select

from passerby.alerts.models import Channel, PostedAlert
from passerby.mail import message as mail_message, send as send_mail
from passerby.net import PublicOnly
from passerby.organizations.access import editors, first_timezone
from passerby.projects.models import Project, StatusEnum
from passerby.reporting.attention import WATCHED, Problem, project_problems
from passerby.reporting.periods import Period
from passerby.reporting.stats import UTC_ZONE
from passerby.text import lasted, when

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession

    from passerby.accounts.models import User
    from passerby.config import Settings
    from passerby.liveness.checks import Change
    from passerby.reporting.stats import AsyncStatsService

log = logging.getLogger(__name__)

# The longest error kept from a failed post (Project.webhook_error).
MAX_ERROR = 300
# What a webhook gets to answer, in seconds.
WEBHOOK_TIMEOUT = 10

# The client alerts are posted with: to public addresses only.
WebhookClient = NewType("WebhookClient", httpx.AsyncClient)


def webhook_client(transport: httpx.AsyncBaseTransport | None = None) -> WebhookClient:
    """Tests pass a transport."""
    return WebhookClient(
        httpx.AsyncClient(timeout=WEBHOOK_TIMEOUT, transport=transport or PublicOnly())
    )


@dataclass(frozen=True)
class Alert:
    """What a project's channels get: a subject (an email's), a text, and
    what happened, for the webhooks that read it: a problem's kind
    ("silence", "drop"…), or a site going "down", "still-down" or back "up"."""

    subject: str
    text: str
    event: str


def project_link(settings: Settings, project: Project) -> str:
    """The address of the project's report, when the app knows its own."""
    url = settings.public_url
    return f"{url.rstrip('/')}/projects/{project.id}/" if url else ""


async def mail_to(
    settings: Settings,
    email: str,
    subject: str,
    text: str,
    headers: dict[str, str] | None = None,
) -> bool:
    """Send a mail, with any other `headers`; whether it went. A failure is
    logged."""
    mail = mail_message(settings, email, subject, text)
    for name, value in (headers or {}).items():
        mail[name] = value
    try:
        await send_mail(settings, mail)
    except OSError as e:  # smtplib's errors, and the relay unreachable
        log.warning("mail to %s failed: %s", email, e)
        return False
    return True


@dataclass(frozen=True)
class Sender:
    """Where alerts go: the webhooks over `client`, the mail as `settings`
    say, and their links to `settings.public_url`."""

    client: httpx.AsyncClient
    settings: Settings
    now: datetime

    def link(self, project: Project) -> str:
        """The report's address, to end a message with; empty without one."""
        link = project_link(self.settings, project)
        return f" {link}" if link else ""

    async def try_channels(self, project: Project, user: User) -> dict[Channel, str]:
        """Send a test alert on each of the project's channels, its email to
        `user` alone: why each failed, or "" where it went. Unlike an
        alert's failure, a test's isn't kept in the project."""
        alert = Alert(
            subject=f"{project.name}: a test",
            text=f"{project.name}: a test, sent from its settings. "
            f"Alerts come here.{self.link(project)}",
            event="test",
        )
        found: dict[Channel, str] = {}
        if project.webhook_url:
            url, body = webhook_request(
                project, alert, project_link(self.settings, project)
            )
            try:
                await post(self.client, url, body, project.webhook_secret, self.now)
                found[Channel.WEBHOOK] = ""
            except httpx.HTTPError as e:
                found[Channel.WEBHOOK] = (str(e) or type(e).__name__)[:MAX_ERROR]
        if Channel.EMAIL in self.channels(project):
            went = await mail_to(self.settings, user.email, alert.subject, alert.text)
            found[Channel.EMAIL] = "" if went else "the mail server refused it"
        return found

    def channels(self, project: Project) -> list[Channel]:
        found = [Channel.WEBHOOK] if project.webhook_url else []
        if project.email_alerts and self.settings.sends_mail:
            found.append(Channel.EMAIL)
        return found

    async def deliver(
        self, channel: Channel, project: Project, people: list[User], alert: Alert
    ) -> bool:
        """Send an alert on one channel; whether it went. An email went when
        one person got it: else, one address that always fails would have the
        others receive it again and again."""
        if channel is Channel.WEBHOOK:
            sent = [await self._post(project, alert)]
        else:
            sent = [
                await mail_to(self.settings, p.email, alert.subject, alert.text)
                for p in people
                if p.is_active
            ]
        if not any(sent):
            return False
        log.info("alert by %s: %s", channel.value, alert.subject)
        return True

    async def _post(self, project: Project, alert: Alert) -> bool:
        """A failure is kept in the project's settings, and logged."""
        url, body = webhook_request(
            project, alert, project_link(self.settings, project)
        )
        try:
            await post(self.client, url, body, project.webhook_secret, self.now)
        except httpx.HTTPError as e:
            log.warning("webhook of %s failed: %s", project.name, e)
            project.webhook_error = (str(e) or type(e).__name__)[:MAX_ERROR]
            project.webhook_failed_at = self.now
            return False
        project.webhook_error = ""
        return True


def problem_alert(project: Project, problem: Problem, link: str) -> Alert:
    """What the channels say of a problem: the project, the problem, and a
    link to the report when the app knows its address."""
    return Alert(
        subject=f"{project.name}: {problem.title}",
        text=f"{project.name}: {problem.title}. {problem.detail}.{link}",
        event=problem.kind,
    )


def incident_alert(change: Change, tz: str, link: str) -> Alert:
    """What the channels say of a site going down, still down, or back."""
    host, incident = change.site.hostname, change.incident
    since = f"since {when(incident.started_at, tz)}: {incident.reason}."
    if change.event == "down":
        subject, text = f"{host} is down", f"{host} is down {since}"
    elif change.event == "still-down":
        subject, text = f"{host} is still down", f"{host} is still down, {since}"
    else:
        assert incident.ended_at is not None  # closed: it has an end
        subject = f"{host} is back up"
        text = f"{host} is back up, after {lasted(incident.ended_at - incident.started_at)}."
    return Alert(subject=subject, text=text + link, event=change.event)


# The services whose webhooks read a message their own way; any other gets
# Slack's {"text"}, which Mattermost reads too, with the alert's parts.
SLACK = "hooks.slack.com"
DISCORD = {"discord.com", "discordapp.com"}
PUSHOVER = "api.pushover.net"


def webhook_request(
    project: Project, alert: Alert, link: str
) -> tuple[httpx.URL, dict[str, Any]]:
    """Where a project's webhook posts an alert, and what, in the form its
    service reads. Pushover's address carries the app's token and the
    user's key (?token=…&user=…): they go in the message instead."""
    url = httpx.URL(project.webhook_url)
    if url.host in DISCORD:
        return url, {"content": alert.text}
    if url.host == PUSHOVER:
        body = {
            "token": url.params.get("token", ""),
            "user": url.params.get("user", ""),
            "title": alert.subject,
            "message": alert.text,
        }
        return url.copy_with(query=None), body | ({"url": link} if link else {})
    if url.host == SLACK:
        return url, {"text": alert.text}
    return url, {
        "text": alert.text,
        "subject": alert.subject,
        "event": alert.event,
        "project": {"id": str(project.id), "name": project.name},
        "link": link,
    }


def webhook_secret() -> str:
    """A new signing secret, as Standard Webhooks writes them."""
    return "whsec_" + base64.b64encode(secrets.token_bytes(24)).decode()


def signature(secret: str, body: bytes, now: datetime) -> dict[str, str]:
    """The headers that sign a post, after Standard Webhooks
    (https://www.standardwebhooks.com/): the receiver computes the same
    HMAC with the project's secret, and refuses a post that differs or is
    old. Its libraries, in many languages, do it."""
    message_id, timestamp = f"msg_{uuid4().hex}", str(int(now.timestamp()))
    key = base64.b64decode(secret.removeprefix("whsec_"))
    signed = f"{message_id}.{timestamp}.".encode() + body
    digest = base64.b64encode(hmac.new(key, signed, sha256).digest()).decode()
    return {
        "webhook-id": message_id,
        "webhook-timestamp": timestamp,
        "webhook-signature": f"v1,{digest}",
    }


async def post(
    client: httpx.AsyncClient,
    url: httpx.URL,
    body: dict[str, Any],
    secret: str,
    now: datetime,
) -> None:
    """Post a message, signed; HTTPError if the webhook refuses it or can't
    be reached."""
    content = json.dumps(body).encode()
    headers = {"content-type": "application/json", **signature(secret, content, now)}
    response = await client.post(url, content=content, headers=headers)
    response.raise_for_status()


async def send_alerts(stats: AsyncStatsService, sender: Sender) -> None:
    """Send each active project's new problems on its channels, judged over
    the last WATCHED as the bell judges them, and forget those gone. What a
    channel failed to send is tried again next time. What was sent is
    committed project by project: should one fail, the others' alerts don't
    go again at the next run."""
    db, now = stats.session, stats.now
    projects = [
        project
        for project in await db.scalars(
            select(Project)
            .where(
                Project.status == StatusEnum.ACTIVE,
                or_(Project.webhook_url != "", Project.email_alerts),
            )
            .order_by(Project.name, Project.id)
        )
        if sender.channels(project)
    ]
    if not projects:
        return
    ids = [project.id for project in projects]
    overview = await stats.get_overview(projects, Period(now - WATCHED, now), UTC_ZONE)
    people = await editors(db, {p.organization_id for p in projects})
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
        to = people[project.organization_id]
        problems = project_problems(overview[project.id], now, first_timezone(to).key)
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
                if await sender.deliver(channel, project, to, alert):
                    db.add(
                        PostedAlert(
                            project_id=project.id, kind=problem.kind, channel=channel
                        )
                    )
        await db.commit()


async def send_incidents(
    db: AsyncSession, sender: Sender, changes: list[Change]
) -> None:
    """Send each incident opened or closed on its project's channels, once:
    a change that fails to go is not tried again."""
    for change in changes:
        project = await db.get_one(Project, change.site.project_id)
        people = await editors(db, [project.organization_id])
        to = people[project.organization_id]
        alert = incident_alert(change, first_timezone(to).key, sender.link(project))
        for channel in sender.channels(project):
            await sender.deliver(channel, project, to, alert)
