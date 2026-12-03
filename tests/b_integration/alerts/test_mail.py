"""Alerts and reports by email, against a real database. The relay is
replaced by a recorder: what was handed to it, or a refusal."""

from __future__ import annotations

from datetime import date, timedelta
from typing import TYPE_CHECKING, cast

import httpx
import pytest
from neozen.core.authz import organization
from neozen.storage.sqlalchemy.factories import role_service
from sqlalchemy import delete, select

from passerby.accounts.models import User
from passerby.alerts import send
from passerby.alerts.models import (
    Channel,
    Frequency,
    PostedAlert,
    ReportRecipient,
    ReportSubscription,
)
from passerby.alerts.reports import send_reports
from passerby.alerts.send import Sender, send_alerts
from passerby.config import Settings
from passerby.organizations.members import Members
from passerby.projects.models import Project
from passerby.reporting.stats import AsyncStatsService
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
    """What the SMTP relay received; `down` makes it refuse, or `refused`
    some addresses."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.received: list[EmailMessage] = []
        self.down = False
        self.refused: set[str] = set()
        monkeypatch.setattr(send, "send_mail", self.send)

    async def send(self, settings: Settings, mail: EmailMessage) -> None:
        if self.down or mail["To"] in self.refused:
            msg = "Connection refused"
            raise ConnectionRefusedError(msg)
        self.received.append(mail)


@pytest.fixture
def relay(monkeypatch) -> Relay:
    return Relay(monkeypatch)


def text(mail: EmailMessage) -> str:
    """The mail's text. Typeshed declares no return type for get_content,
    which zuban reads as None."""
    return cast("str", mail.get_content())


async def report(db_session, now=NOW) -> None:
    await send_reports(AsyncStatsService(db_session, now), SETTINGS)
    await db_session.flush()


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

    await report(db_session, NOW.replace(hour=6))  # 06:00 UTC: too early
    assert relay.received == []
    await report(db_session)
    await report(db_session, NOW + timedelta(hours=2))

    [mail] = relay.received
    assert mail["To"] == "u@example.com"
    assert mail["Subject"] == "Lab: your week, 8 Jun to 14 Jun 2026"
    body = text(mail)
    assert "Visits                 1" in body
    assert "/docs" in body
    assert "start=2026-06-08&end=2026-06-14" in body
    subscription = (await db_session.scalars(select(ReportSubscription))).one()
    assert subscription.last_sent_on == date(2026, 6, 15)


async def test_a_refused_report_goes_at_the_next_turn(world, db_session, relay) -> None:
    project = await world.project("Lab")
    await subscribe(world, db_session, project, world.user)
    relay.down = True

    await report(db_session)
    relay.down = False
    await report(db_session, NOW + timedelta(minutes=15))

    assert len(relay.received) == 1


async def test_a_former_viewer_loses_the_report(world, db_session, relay) -> None:
    project = await world.project("Lab")
    viewer = User.new("v@example.com", "v")
    db_session.add(viewer)
    await db_session.flush()
    members = Members(db_session, SETTINGS)
    await members.add_guest(project, viewer, by=world.user)
    await subscribe(world, db_session, project, viewer)
    await report(db_session)
    assert [m["To"] for m in relay.received] == ["v@example.com"]

    await members.remove_guest(project, viewer, by=world.user)
    await subscribe(world, db_session, project, world.user)  # the owner's stays
    await report(db_session, NOW + timedelta(days=7))

    owners = await db_session.scalars(select(ReportSubscription.user_id))
    assert list(owners) == [world.user.id]


async def test_a_report_dropped_while_it_goes_stops_no_other(
    world, db_session, relay, monkeypatch
) -> None:
    """The user drops a report as it is mailed: the others still go."""
    project = await world.project("Lab")
    other = User.new("o@example.com", "o")
    db_session.add(other)
    await db_session.flush()
    await Members(db_session, SETTINGS).add_guest(project, other, by=world.user)
    for user in (world.user, other):
        await subscribe(world, db_session, project, user)

    users = {user.email: user.id for user in (world.user, other)}

    async def dropped_meanwhile(settings: Settings, mail: EmailMessage) -> None:
        await relay.send(settings, mail)
        if len(relay.received) == 1:
            # As the account page would, in a transaction of its own: the
            # run's session doesn't hear of it.
            await db_session.execute(
                delete(ReportSubscription).where(
                    ReportSubscription.user_id == users[mail["To"]]
                ),
                execution_options={"synchronize_session": False},
            )

    monkeypatch.setattr(send, "send_mail", dropped_meanwhile)
    await report(db_session)

    assert sorted(mail["To"] for mail in relay.received) == sorted(users)


async def test_alerts_by_email_go_once_each(world, db_session, relay) -> None:
    project = await world.project("Quiet", email_alerts=True)
    await world.visit(await world.site(project), NOW - timedelta(days=3))

    await run(db_session, send_alerts)
    await run(db_session, send_alerts)

    [mail] = relay.received
    assert mail["Subject"] == "Quiet: No traffic for 3 days"
    channels = await db_session.scalars(select(PostedAlert.channel))
    assert list(channels) == [Channel.EMAIL]


async def test_alerts_sent_before_a_failure_stay_sent(
    world, db_session, relay, monkeypatch
) -> None:
    """Recorded project by project: the next run sends the others' again
    no more than if all had gone well."""
    for name in ("A", "B"):
        project = await world.project(name, email_alerts=True)
        await world.visit(await world.site(project), NOW - timedelta(days=3))

    async def failing(settings: Settings, mail: EmailMessage) -> None:
        if mail["Subject"].startswith("B:"):
            msg = "a bug"
            raise RuntimeError(msg)
        await relay.send(settings, mail)

    monkeypatch.setattr(send, "send_mail", failing)
    with pytest.raises(RuntimeError):
        await run(db_session, send_alerts)
    await db_session.rollback()
    monkeypatch.setattr(send, "send_mail", relay.send)
    await run(db_session, send_alerts)

    assert [mail["Subject"][0] for mail in relay.received] == ["A", "B"]


async def test_alerts_by_email_go_to_owners_and_editors(
    world, db_session, relay
) -> None:
    """Not to who only reads, nor to a deactivated account."""
    await world.project("Quiet", email_alerts=True)
    people = {
        name: User.new(f"{name}@example.com", name)
        for name in ("editor", "viewer", "gone", "guest")
    }
    db_session.add_all(people.values())
    people["gone"].is_active = False
    await db_session.flush()
    roles = role_service(db_session)
    here = organization(world.organization_id)
    for name, role in (("editor", "editor"), ("viewer", "viewer"), ("gone", "editor")):
        await roles.assign_role(people[name].subject_id, role, scope=here)
    project = (await db_session.scalars(select(Project))).one()
    await Members(db_session, SETTINGS).add_guest(
        project, people["guest"], by=world.user
    )
    await world.visit(await world.site(project), NOW - timedelta(days=3))

    relay.refused = {"editor@example.com"}
    await run(db_session, send_alerts)
    relay.refused = set()
    await run(db_session, send_alerts)
    sent = [mail["To"] for mail in relay.received]
    await db_session.execute(delete(PostedAlert))
    await run(db_session, send_alerts)

    assert sent == ["u@example.com"]  # not again for the address that failed
    again = [mail["To"] for mail in relay.received[1:]]
    assert again == ["u@example.com", "editor@example.com"]


async def test_a_readers_report_leaves_out_what_needs_a_look(
    world, db_session, relay
) -> None:
    project = await world.project("Quiet")
    await world.visit(await world.site(project), NOW - timedelta(days=4))
    viewer = User.new("v@example.com", "v")
    db_session.add(viewer)
    await db_session.flush()
    await Members(db_session, SETTINGS).add_guest(project, viewer, by=world.user)
    for user in (world.user, viewer):
        await subscribe(world, db_session, project, user)

    await report(db_session)

    told = {m["To"]: "Needs a look" in text(m) for m in relay.received}
    assert told == {"u@example.com": True, "v@example.com": False}


async def test_a_report_to_an_address_without_an_account(
    world, db_session, relay
) -> None:
    """What a share link shows, with the link that stops it, once."""
    project = await world.project("Quiet")
    await world.visit(await world.site(project), NOW - timedelta(days=4))
    db_session.add(
        ReportRecipient(
            project_id=project.id,
            email="board@client.example",
            frequency=Frequency.WEEKLY,
            last_sent_on=date(2026, 6, 10),
            token="t0k3n",
        )
    )
    await db_session.flush()

    await report(db_session)
    await report(db_session, NOW + timedelta(hours=1))

    [mail] = relay.received
    body = text(mail)
    assert mail["To"] == "board@client.example"
    assert mail["List-Unsubscribe"] == "<https://stats/reports/stop/t0k3n>"
    assert mail["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert "this link stops it: https://stats/reports/stop/t0k3n" in body
    assert "Needs a look" not in body  # for whoever sets the project up
    assert "/projects/" not in body  # a page they couldn't open
    recipient = (await db_session.scalars(select(ReportRecipient))).one()
    assert recipient.last_sent_on == date(2026, 6, 15)


async def test_no_report_to_an_address_without_public_url(
    world, db_session, relay
) -> None:
    project = await world.project("Quiet")
    db_session.add(
        ReportRecipient(
            project_id=project.id,
            email="board@client.example",
            frequency=Frequency.WEEKLY,
            last_sent_on=date(2026, 6, 10),
            token="t0k3n",
        )
    )
    await db_session.flush()

    unknown = SETTINGS.model_copy(update={"public_url": ""})
    await send_reports(AsyncStatsService(db_session, NOW), unknown)

    assert relay.received == []
