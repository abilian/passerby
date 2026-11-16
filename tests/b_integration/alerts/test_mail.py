"""Alerts and reports by email, against a real database. The relay is
replaced by a recorder: what was handed to it, or a refusal."""

from __future__ import annotations

from datetime import date, timedelta
from typing import TYPE_CHECKING

import httpx
import pytest
from sqlalchemy import select

from app.accounts.models import User
from app.alerts import reports, send
from app.alerts.models import Channel, Frequency, PostedAlert, ReportSubscription
from app.alerts.reports import send_reports
from app.alerts.send import Sender, send_alerts
from app.config import Settings
from app.reporting.stats import AsyncStatsService
from app.sharing.models import ProjectViewer
from tests.b_integration.conftest import NOW  # a Monday, 12:00 UTC

if TYPE_CHECKING:
    from email.message import EmailMessage

pytestmark = pytest.mark.anyio

SETTINGS = Settings(
    DATABASE_URL="sqlite://",
    DEBUG=True,
    SMTP_HOST="127.0.0.1",
    SMTP_FROM="noreply@example.com",
    PUBLIC_URL="https://stats",
)


class Relay:
    """What the SMTP relay received; `down` makes it refuse."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.received: list[EmailMessage] = []
        self.down = False
        for module in (reports, send):
            monkeypatch.setattr(module, "send_mail", self.send)

    async def send(self, settings: Settings, mail: EmailMessage) -> None:
        if self.down:
            msg = "Connection refused"
            raise ConnectionRefusedError(msg)
        self.received.append(mail)


@pytest.fixture
def relay(monkeypatch) -> Relay:
    return Relay(monkeypatch)


async def run(db_session, job, now=NOW) -> None:
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200))
    ) as client:
        await job(AsyncStatsService(db_session, now), Sender(client, SETTINGS, now))
    await db_session.flush()


async def subscribe(world, db_session, project, user, frequency=Frequency.WEEKLY):
    db_session.add(
        ReportSubscription(
            user_id=user.id,
            project_id=project.id,
            frequency=frequency,
            last_sent_on=date(2026, 6, 10),
        )
    )
    await db_session.flush()


async def test_a_weekly_report_goes_once(world, db_session, relay) -> None:
    project = await world.project("Lab")
    await world.visit(await world.site(project), NOW - timedelta(days=3), "/", "/docs")
    await subscribe(world, db_session, project, world.user)

    await run(db_session, send_reports, NOW.replace(hour=6))  # 06:00 UTC: too early
    assert relay.received == []
    await run(db_session, send_reports)
    await run(db_session, send_reports, NOW + timedelta(hours=2))

    [mail] = relay.received
    assert mail["To"] == "u@example.com"
    assert mail["Subject"] == "Lab: your week, 8 Jun to 14 Jun 2026"
    body = mail.get_content()
    assert "Visits                 1" in body
    assert "/docs" in body
    assert "start=2026-06-08&end=2026-06-14" in body
    subscription = await db_session.scalar(select(ReportSubscription))
    assert subscription.last_sent_on == date(2026, 6, 15)


async def test_a_refused_report_goes_at_the_next_turn(world, db_session, relay) -> None:
    project = await world.project("Lab")
    await subscribe(world, db_session, project, world.user)
    relay.down = True

    await run(db_session, send_reports)
    relay.down = False
    await run(db_session, send_reports, NOW + timedelta(minutes=15))

    assert len(relay.received) == 1


async def test_a_former_viewer_loses_the_report(world, db_session, relay) -> None:
    project = await world.project("Lab")
    viewer = User(username="v", email="v@example.com", password_hash="x")
    db_session.add(viewer)
    await db_session.flush()
    db_session.add(ProjectViewer(project_id=project.id, user_id=viewer.id))
    await subscribe(world, db_session, project, viewer)
    await run(db_session, send_reports)
    assert [m["To"] for m in relay.received] == ["v@example.com"]

    await db_session.execute(ProjectViewer.__table__.delete())
    await subscribe(world, db_session, project, world.user)  # the owner's stays
    await run(db_session, send_reports, NOW + timedelta(days=7))

    owners = await db_session.scalars(select(ReportSubscription.user_id))
    assert list(owners) == [world.user.id]


async def test_alerts_by_email_go_once_each(world, db_session, relay) -> None:
    project = await world.project("Quiet", email_alerts=True)
    await world.visit(await world.site(project), NOW - timedelta(days=3))

    await run(db_session, send_alerts)
    await run(db_session, send_alerts)

    [mail] = relay.received
    assert mail["Subject"] == "Quiet: No traffic for 3 days"
    channels = await db_session.scalars(select(PostedAlert.channel))
    assert list(channels) == [Channel.EMAIL]
