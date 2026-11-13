"""The dashboard, over HTTP."""

from __future__ import annotations

from datetime import timedelta

import pytest
from litestar.testing import AsyncTestClient
from sqlalchemy import select, update

from app.db import utcnow
from app.reporting.models import Dismissal
from tests.c_e2e.conftest import add_visit, make_project

pytestmark = pytest.mark.anyio


async def test_dashboard_requires_auth(litestar_app) -> None:
    async with AsyncTestClient(app=litestar_app) as client:
        response = await client.get("/dashboard/")

    assert response.status_code == 401


async def test_dashboard_rejects_an_invalid_session(litestar_app) -> None:
    async with AsyncTestClient(
        app=litestar_app, cookies={"aa_session": "invalid_session_cookie"}
    ) as client:
        response = await client.get("/dashboard/")

    assert response.status_code == 401


async def test_dashboard_lists_the_users_projects(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    make_project(db_session, owner, "lab.example.com", name="Lab")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.get("/dashboard/")

    assert response.status_code == 200
    assert "Lab" in response.text


async def test_projects_are_listed_by_name_whatever_the_case(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    make_project(db_session, owner, "b.example.com", name="Beta")
    make_project(db_session, owner, "a.example.com", name="alpha")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.get("/dashboard/")

    page = response.text
    assert page.index(">alpha<") < page.index(">Beta<")


async def test_a_project_with_several_sites_lists_them(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "*.example.com", name="Lab")
    add_visit(db_session, project, "a.example.com", "/")
    add_visit(db_session, project, "b.example.com", "/")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.get("/dashboard/")

    page = response.text
    assert "2 sites" in page
    assert f'href="/projects/{project.id}/?range=7d&amp;site=a.example.com"' in page
    assert page.count(f'data-aa-row-of="sites-{project.id}" hidden') == 2


async def test_a_silent_project_needs_attention(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "quiet.example.com", name="Quiet")
    add_visit(db_session, project, "quiet.example.com", "/", ago=timedelta(days=3))

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.get("/dashboard/")

    assert "Needs attention" in response.text
    assert "No traffic for 3 days" in response.text


async def test_dismiss_all(litestar_app, db_session, owner, owner_cookies) -> None:
    """Hidden for a while, for the user who dismissed them; back to the
    overview as it was, and never elsewhere."""
    project = make_project(db_session, owner, "quiet.example.com", name="Quiet")
    add_visit(db_session, project, "quiet.example.com", "/", ago=timedelta(days=3))
    keys = f"{project.id}:silence"

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        before = await client.get("/dashboard/?range=30d")
        dismissed = await client.post(
            "/dashboard/dismiss",
            data={"keys": keys, "next": "/dashboard/?range=30d"},
            follow_redirects=False,
        )
        after = await client.get("/dashboard/?range=30d")
        elsewhere = await client.post(
            "/dashboard/dismiss",
            data={"keys": keys, "next": "https://evil.example/"},
            follow_redirects=False,
        )

    assert f'name="keys" value="{keys}"' in before.text
    assert dismissed.headers["location"] == "/dashboard/?range=30d"
    assert "No traffic for 3 days" not in after.text
    assert "Needs attention" not in after.text
    assert elsewhere.headers["location"] == "/dashboard/"
    db_session.expire_all()
    assert db_session.scalars(select(Dismissal.key)).all() == [keys]  # not twice

    # A week later, what is still wrong shows again.
    db_session.execute(
        update(Dismissal).values(created_at=utcnow() - timedelta(days=8))
    )
    db_session.commit()
    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        later = await client.get("/dashboard/?range=30d")
    assert "No traffic for 3 days" in later.text


async def test_dismiss_one(litestar_app, db_session, owner, owner_cookies) -> None:
    """Each row has its own button, which hides that problem only."""
    quiet = make_project(db_session, owner, "quiet.example.com", name="Quiet")
    still = make_project(db_session, owner, "still.example.com", name="Still")
    add_visit(db_session, quiet, "quiet.example.com", "/", ago=timedelta(days=3))
    add_visit(db_session, still, "still.example.com", "/", ago=timedelta(days=4))

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        before = await client.get("/dashboard/?range=30d")
        await client.post("/dashboard/dismiss", data={"keys": f"{quiet.id}:silence"})
        after = await client.get("/dashboard/?range=30d")

    assert f'name="keys" value="{quiet.id}:silence"' in before.text
    assert f'name="keys" value="{still.id}:silence"' in before.text
    assert "No traffic for 3 days" not in after.text
    assert "No traffic for 4 days" in after.text


def order(html: str, *names: str) -> list[str]:
    """The names, in the order the page shows them."""
    return sorted(names, key=lambda name: html.index(f"<strong>{name}</strong>"))


async def test_star_a_project(litestar_app, db_session, owner, owner_cookies) -> None:
    """Starred on its page; first on the overview, whatever the order, or
    alone with the starred switch."""
    big = make_project(db_session, owner, "big.example.com", name="Big")
    small = make_project(db_session, owner, "small.example.com", name="Small")
    for host in ("a", "b", "c"):  # a site each, as add_visit makes one
        add_visit(db_session, big, f"{host}.big.example.com", "/")
    page = f"/projects/{small.id}/"

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        before = await client.get("/dashboard/?range=7d")
        starred = await client.post(
            page + "star", data={"next": page + "?range=7d"}, follow_redirects=False
        )
        report = await client.get(page)
        after = await client.get("/dashboard/?range=7d")
        only = await client.get("/dashboard/?range=7d&starred=1")
        elsewhere = await client.post(
            page + "star", data={"next": "https://evil"}, follow_redirects=False
        )
        unstarred = await client.get("/dashboard/?range=7d")

    assert order(before.text, "Big", "Small") == ["Big", "Small"]
    assert starred.headers["location"] == page + "?range=7d"
    assert 'aria-pressed="true"' in report.text
    assert order(after.text, "Big", "Small") == ["Small", "Big"]
    assert 'title="Starred"' in after.text
    assert "<strong>Small</strong>" in only.text
    assert "<strong>Big</strong>" not in only.text
    assert elsewhere.headers["location"] == page  # never off the project
    assert order(unstarred.text, "Big", "Small") == ["Big", "Small"]


async def test_sort_by_a_column(litestar_app, db_session, owner, owner_cookies) -> None:
    big = make_project(db_session, owner, "big.example.com", name="Big")
    make_project(db_session, owner, "small.example.com", name="Small")
    add_visit(db_session, big, "big.example.com", "/")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        by_visits = await client.get("/dashboard/?range=7d")
        reversed_ = await client.get("/dashboard/?range=7d&sort=-visits")
        by_name = await client.get("/dashboard/?range=7d&sort=-name")
        nonsense = await client.get("/dashboard/?range=7d&sort=drop table")

    assert order(by_visits.text, "Big", "Small") == ["Big", "Small"]
    assert 'aria-sort="descending"' in by_visits.text
    assert "sort=-visits" in by_visits.text  # its title reverses it
    assert order(reversed_.text, "Big", "Small") == ["Small", "Big"]
    assert order(by_name.text, "Big", "Small") == ["Small", "Big"]
    assert nonsense.status_code == 200
