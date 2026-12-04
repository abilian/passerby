"""Email reports: a project's day, week or month, in a plain-text email, to the
users who asked for it on their account page. Sent by the worker."""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select, update

from passerby.accounts.models import Subject, User
from passerby.accounts.roles import Permission
from passerby.alerts.models import Frequency, ReportRecipient, ReportSubscription
from passerby.alerts.send import mail_to, project_link
from passerby.organizations.access import Access, editors, first_timezone
from passerby.projects.models import Project, StatusEnum
from passerby.reporting.attention import find_attention
from passerby.reporting.periods import Period, local_midnight
from passerby.text import DASH, duration, num

if TYPE_CHECKING:
    from passerby.config import Settings
    from passerby.reporting.attention import Problem
    from passerby.reporting.stats import AsyncStatsService, Report

log = logging.getLogger(__name__)

# Reports go out from this hour, in each user's timezone: read with the
# morning's mail.
SEND_HOUR = 7
# The rows of each table a report lists.
TOP_ROWS = 5
# What a report covers, as its text says it.
UNITS = {Frequency.DAILY: "day", Frequency.WEEKLY: "week", Frequency.MONTHLY: "month"}


def due_day(frequency: Frequency, now: datetime) -> date:
    """The latest day a report was due, as of `now` (local): the last day,
    Monday or 1st whose SEND_HOUR has come."""
    today = now.date() - timedelta(days=1 if now.hour < SEND_HOUR else 0)
    if frequency is Frequency.DAILY:
        return today
    if frequency is Frequency.WEEKLY:
        return today - timedelta(days=today.weekday())
    return today.replace(day=1)


def covered(frequency: Frequency, day: date) -> tuple[date, date]:
    """The first and last local days a report due on `day` covers: the day,
    week or month that ended the day before."""
    last = day - timedelta(days=1)
    if frequency is Frequency.DAILY:
        return last, last
    if frequency is Frequency.WEEKLY:
        return day - timedelta(days=7), last
    return last.replace(day=1), last


def due(
    frequency: Frequency, last_sent_on: date, now: datetime, tz: ZoneInfo
) -> tuple[date, tuple[date, date], Period] | None:
    """The report due, if one is: the day it was due, the local days it
    covers, and that period; None if it went already."""
    day = due_day(frequency, now.astimezone(tz))
    if last_sent_on >= day:
        return None
    first, last = covered(frequency, day)
    period = Period(
        local_midnight(first, tz), local_midnight(last + timedelta(days=1), tz)
    )
    return day, (first, last), period


def stop_link(settings: Settings, recipient: ReportRecipient) -> str:
    """The address that stops a recipient's reports."""
    return f"{settings.public_url.rstrip('/')}/reports/stop/{recipient.token}"


def change(current: float, previous: float, unit: str) -> str:
    """How a figure moved: "+12% on the week before"."""
    if not previous:
        return "" if not current else f"none the {unit} before"
    pct = round((current - previous) * 100 / previous)
    return f"{pct:+d}% on the {unit} before"


def report_text(
    project: Project,
    frequency: Frequency,
    days: tuple[date, date],
    report: Report,
    problems: list[Problem],
    link: str,
    stop: str = "your account page changes that",
) -> tuple[str, str]:
    """A report's subject and body, in plain text: it reads the same in every
    mail client. It ends with how to `stop` it."""
    first, last = days
    unit = UNITS[frequency]
    span = (
        f"{last.day} {last:%b %Y}"
        if first == last
        else f"{first.day} {first:%b} to {last.day} {last:%b %Y}"
    )
    before = report.compare
    assert before is not None  # get_stats compares with the period before
    figures = [
        ("Visits", num(report.visits), change(report.visits, before.visits, unit)),
        (
            "Page views",
            num(report.pageviews),
            change(report.pageviews, before.pageviews, unit),
        ),
        (
            "Bounce rate",
            f"{report.bounce_rate_pct:.0f}%"
            if report.bounce_rate_pct is not None
            else DASH,
            "",
        ),
        ("Visit duration", duration(report.avg_visit_duration), ""),
    ]
    lines = [f"{project.name}, {span}", ""]
    lines += [
        f"{label:<16}{value:>8}   {moved}".rstrip() for label, value, moved in figures
    ]
    for title, rows in (
        ("Top pages", report.pages),
        ("Top referrers", report.referrers),
    ):
        if rows:
            lines += ["", title]
            lines += [
                f"{num(row['count']):>8}  {row['value']}" for row in rows[:TOP_ROWS]
            ]
    if problems:
        lines += ["", "Needs a look"]
        lines += [f"- {p.title}: {p.detail}" for p in problems]
    if link:
        query = f"?range=custom&start={first}&end={last}"
        lines += ["", f"The full report: {link}{query}"]
    lines += [
        "",
        f"You get this report every {unit}; {stop}.",
    ]
    return f"{project.name}: your {unit}, {span}", "\n".join(lines) + "\n"


async def send_reports(stats: AsyncStatsService, settings: Settings) -> None:
    """Send each report that is due, in its user's timezone. A user who may
    no longer read the project loses the subscription; a mail that fails
    goes again at the next turn. Each report sent is committed at once, so
    that a later failure doesn't send it again."""
    db, now = stats.session, stats.now
    access = Access(db)
    rows = await db.execute(
        select(ReportSubscription, User, Project)
        .join(User, User.id == ReportSubscription.user_id)
        .join(User.subject)
        .join(Project, Project.id == ReportSubscription.project_id)
        .where(Subject.is_active, Project.status == StatusEnum.ACTIVE)
    )
    for subscription, user, project in rows.tuples():
        if not await access.may(user, Permission.READ, project):
            await db.execute(
                delete(ReportSubscription).where(
                    ReportSubscription.id == subscription.id
                )
            )
            continue
        tz = ZoneInfo(user.timezone)
        report_due = due(subscription.frequency, subscription.last_sent_on, now, tz)
        if report_due is None:
            continue
        day, (first, last), period = report_due
        report = await stats.get_stats(project, period, tz)
        # For those who set it up to act on.
        problems = (
            [
                p
                for _, p in (
                    await find_attention(stats, user, [project], is_staff=False)
                ).problems
            ]
            if await access.may(user, Permission.UPDATE, project)
            else []
        )
        subject, text = report_text(
            project,
            subscription.frequency,
            (first, last),
            report,
            problems,
            project_link(settings, project),
        )
        if not await mail_to(settings, user.email, subject, text):
            continue
        log.info("report sent to %s: %s", user.email, subject)
        # Through the table, not the loaded row: a subscription the user
        # dropped meanwhile is no longer there to update, and the run goes on.
        await db.execute(
            update(ReportSubscription)
            .where(ReportSubscription.id == subscription.id)
            .values(last_sent_on=day)
        )
        await db.commit()
    await send_to_recipients(stats, settings)


async def send_to_recipients(stats: AsyncStatsService, settings: Settings) -> None:
    """Send each report due to an address without an account, in the
    timezone of the project's organization: what a share link shows, and
    the link that stops it, with the headers that let a mail client offer
    it (RFC 8058). Without PUBLIC_URL, none goes: there would be no link."""
    if not settings.public_url:
        return
    db, now = stats.session, stats.now
    rows = await db.execute(
        select(ReportRecipient, Project)
        .join(Project, Project.id == ReportRecipient.project_id)
        .where(Project.status == StatusEnum.ACTIVE)
    )
    for recipient, project in rows.tuples():
        people = await editors(db, [project.organization_id])
        tz = first_timezone(people[project.organization_id])
        report_due = due(recipient.frequency, recipient.last_sent_on, now, tz)
        if report_due is None:
            continue
        day, days, period = report_due
        report = await stats.get_stats(project, period, tz)
        stop = stop_link(settings, recipient)
        subject, text = report_text(
            project, recipient.frequency, days, report, [], "",
            stop=f"this link stops it: {stop}",
        )  # fmt: skip
        headers = {
            "List-Unsubscribe": f"<{stop}>",
            "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        }
        if not await mail_to(settings, recipient.email, subject, text, headers):
            continue
        log.info("report sent to %s: %s", recipient.email, subject)
        await db.execute(
            update(ReportRecipient)
            .where(ReportRecipient.id == recipient.id)
            .values(last_sent_on=day)
        )
        await db.commit()
