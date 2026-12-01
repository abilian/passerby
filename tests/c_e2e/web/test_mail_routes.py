"""Email, from the pages: the reports a user asks for, and alerts by email.
Offered only by an instance that sends mail."""

from __future__ import annotations

import pytest
from litestar.testing import AsyncTestClient
from sqlalchemy import select

from passerby.alerts.models import Frequency, ReportSubscription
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
