"""What needs attention: the bell's count, its page, and dismissing."""

from __future__ import annotations

from datetime import timedelta

import pytest
from litestar.testing import AsyncTestClient
from sqlalchemy import select, update

from passerby.accounts.roles import Role
from passerby.db import utcnow
from passerby.projects.models import UnclaimedHost
from passerby.reporting.models import Dismissal
from tests.c_e2e.conftest import add_visit, make_project

pytestmark = pytest.mark.anyio


async def test_the_bell_counts_and_its_page_lists(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "quiet.example.com", name="Quiet")
    add_visit(db_session, project, "quiet.example.com", "/", ago=timedelta(days=3))
    owner.grant(Role.STAFF)
    db_session.add(UnclaimedHost(hostname="new.lab.example.com", hits=3))
    db_session.commit()

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        dashboard = await client.get("/dashboard/")
        page = await client.get("/attention/")

    # The silence, and the unclaimed hostnames as one.
    assert 'aria-label="Needs attention: 2"' in dashboard.text
    assert "No traffic for 3 days" in page.text
    assert "new.lab.example.com" in page.text


async def test_nothing_needs_attention(litestar_app, owner_cookies) -> None:
    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        page = await client.get("/attention/")

    assert 'aria-label="Needs attention"' in page.text  # no count
    assert "Nothing needs attention" in page.text


async def test_dismiss_all(litestar_app, db_session, owner, owner_cookies) -> None:
    """Hidden for a while, for the user who dismissed them, and the bell
    counts again at once."""
    project = make_project(db_session, owner, "quiet.example.com", name="Quiet")
    add_visit(db_session, project, "quiet.example.com", "/", ago=timedelta(days=3))
    keys = f"{project.id}:silence"

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        before = await client.get("/attention/")
        dismissed = await client.post(
            "/attention/dismiss", data={"keys": keys}, follow_redirects=False
        )
        after = await client.get("/attention/")

    assert f'name="keys" value="{keys}"' in before.text
    assert 'aria-label="Needs attention: 1"' in before.text
    assert dismissed.headers["location"] == "/attention/"
    assert "No traffic for 3 days" not in after.text
    assert 'aria-label="Needs attention"' in after.text
    db_session.expire_all()
    assert db_session.scalars(select(Dismissal.key)).all() == [keys]

    # A week later, what is still wrong shows again.
    db_session.execute(
        update(Dismissal).values(created_at=utcnow() - timedelta(days=8))
    )
    db_session.commit()
    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        later = await client.get("/attention/")
    assert "No traffic for 3 days" in later.text


async def test_dismiss_one(litestar_app, db_session, owner, owner_cookies) -> None:
    """Each row has its own button, which hides that problem only."""
    quiet = make_project(db_session, owner, "quiet.example.com", name="Quiet")
    still = make_project(db_session, owner, "still.example.com", name="Still")
    add_visit(db_session, quiet, "quiet.example.com", "/", ago=timedelta(days=3))
    add_visit(db_session, still, "still.example.com", "/", ago=timedelta(days=4))

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        before = await client.get("/attention/")
        await client.post("/attention/dismiss", data={"keys": f"{quiet.id}:silence"})
        after = await client.get("/attention/")

    assert f'name="keys" value="{quiet.id}:silence"' in before.text
    assert f'name="keys" value="{still.id}:silence"' in before.text
    assert "No traffic for 3 days" not in after.text
    assert "No traffic for 4 days" in after.text
