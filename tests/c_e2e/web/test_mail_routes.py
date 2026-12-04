"""Email, from the pages: the reports a user asks for, and alerts by email.
Offered only by an instance that sends mail."""

from __future__ import annotations

import pytest
from litestar.testing import AsyncTestClient
from sqlalchemy import select

from passerby.alerts.models import Frequency, ReportRecipient, ReportSubscription
from passerby.db import utcnow
from passerby.projects.models import Project
from tests.c_e2e.conftest import E2ETestSettings, create_test_app, make_project

pytestmark = pytest.mark.anyio


@pytest.fixture
def mailing_app(db_session):
    """The app of an instance with a mail relay."""
    return create_test_app(
        E2ETestSettings(SMTP_HOST="127.0.0.1", SMTP_FROM="noreply@example.com")
    )


async def test_choose_email_reports(
    mailing_app, db_session, owner, owner_cookies
) -> None:
    lab = make_project(db_session, owner, "lab.example.com", name="Lab")
    shop = make_project(db_session, owner, "shop.example.com", name="Shop")
    before = utcnow().date()

    async with AsyncTestClient(app=mailing_app, cookies=owner_cookies) as client:
        page = await client.get("/account/")
        saved = await client.post(
            "/account/reports",
            data={f"report-{lab.id}": "weekly", f"report-{shop.id}": "monthly"},
            follow_redirects=False,
        )
        await client.post(
            "/account/reports",
            data={f"report-{lab.id}": "monthly", f"report-{shop.id}": ""},
        )
        again = await client.get("/account/")

    assert "Email reports" in page.text
    assert saved.headers["location"] == "/account/?done=reports"
    [subscription] = db_session.scalars(select(ReportSubscription)).all()
    assert (subscription.project_id, subscription.frequency) == (
        lab.id,
        Frequency.MONTHLY,
    )
    # Asked for today: the first report goes on the next 1st. (Today, in
    # the owner's zone, UTC: either side of a midnight the test crossed.)
    assert subscription.last_sent_on in {before, utcnow().date()}
    assert '<option value="monthly" selected>' in again.text


async def test_alerts_by_email_from_the_settings(
    mailing_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "example.com")

    async with AsyncTestClient(app=mailing_app, cookies=owner_cookies) as client:
        alerts = f"/projects/{project.id}/settings/alerts/"
        page = await client.get(alerts)
        await client.post(alerts, data={"email_alerts": "on"})

    assert "Email them to the owners and editors too" in page.text
    db_session.expire_all()
    assert db_session.get_one(Project, project.id).email_alerts


async def test_no_mail_no_offer(litestar_app, db_session, owner, owner_cookies) -> None:
    project = make_project(db_session, owner, "example.com")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        account = await client.get("/account/")
        settings = await client.get(f"/projects/{project.id}/settings/alerts/")

    assert "Email reports" not in account.text
    assert "Email them to me" not in settings.text


@pytest.fixture
def reporting_app(db_session):
    """An instance that sends mail and knows its address: its reports can
    carry the link that stops them."""
    return create_test_app(
        E2ETestSettings(
            SMTP_HOST="127.0.0.1",
            SMTP_FROM="noreply@example.com",
            PUBLIC_URL="https://stats.example.com",
        )
    )


async def test_reports_to_addresses_without_an_account(
    reporting_app, db_session, owner, owner_cookies
) -> None:
    lab = make_project(db_session, owner, "lab.example.com", name="Lab")
    sharing = f"/projects/{lab.id}/settings/sharing/"
    add = f"/projects/{lab.id}/recipients/"

    async with AsyncTestClient(app=reporting_app, cookies=owner_cookies) as client:
        await client.post(
            add, data={"email": "Board@Client.example", "frequency": "weekly"}
        )
        await client.post(
            add, data={"email": "board@client.example", "frequency": "monthly"}
        )
        refused = await client.post(add, data={"email": "nope", "frequency": "weekly"})
        page = await client.get(sharing)
        [recipient] = db_session.scalars(select(ReportRecipient)).all()
        await client.post(f"/projects/{lab.id}/recipients/{recipient.id}/delete")

    assert refused.status_code == 400
    assert "An email address, and daily, weekly or monthly." in refused.text
    # One address, changed rather than added twice.
    assert (recipient.email, recipient.frequency) == (
        "board@client.example",
        Frequency.MONTHLY,
    )
    assert "board@client.example" in page.text
    db_session.expire_all()
    assert db_session.scalars(select(ReportRecipient)).all() == []


async def test_no_reports_without_an_address_of_the_instance(
    mailing_app, db_session, owner, owner_cookies
) -> None:
    """Without PUBLIC_URL, a report couldn't link to what stops it."""
    lab = make_project(db_session, owner, "lab.example.com", name="Lab")
    async with AsyncTestClient(app=mailing_app, cookies=owner_cookies) as client:
        page = await client.get(f"/projects/{lab.id}/settings/sharing/")
    assert 'id="reports"' not in page.text


async def test_the_link_in_a_report_stops_it(reporting_app, db_session, owner) -> None:
    """Opened, it asks: mail scanners open links. Posted, by the page or a
    mail client's button, it stops the reports, without a session."""
    lab = make_project(db_session, owner, "lab.example.com", name="Lab")
    db_session.add(
        ReportRecipient(
            project_id=lab.id,
            email="board@client.example",
            frequency=Frequency.WEEKLY,
            last_sent_on=utcnow().date(),
            token="t0k3n",
        )
    )
    db_session.commit()
    stop = "/reports/stop/t0k3n/"

    async with AsyncTestClient(app=reporting_app) as client:
        asked = await client.get(stop)
        kept = db_session.scalars(select(ReportRecipient)).all()
        # As a mail client posts it (RFC 8058): no origin, no cookie.
        stopped = await client.post(stop, data={"List-Unsubscribe": "One-Click"})
        again = await client.get(stop)

    assert "board@client.example" in asked.text
    assert "Stop these reports" in asked.text
    assert len(kept) == 1
    assert stopped.status_code == 200
    assert "no more of these reports" in stopped.text
    db_session.expire_all()
    assert db_session.scalars(select(ReportRecipient)).all() == []
    assert again.status_code == 404
