"""Share links: a project's report for people without an account."""

from __future__ import annotations

import pytest
from litestar.testing import AsyncTestClient
from sqlalchemy import select

from app.accounts.models import User
from app.sharing.models import ShareLink
from tests.c_e2e.conftest import add_visit, as_device, make_project

pytestmark = pytest.mark.anyio


def links(db_session) -> list[ShareLink]:
    db_session.expire_all()
    return list(db_session.scalars(select(ShareLink)))


async def test_share_then_revoke(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "example.com", name="Lab")
    add_visit(db_session, project, "example.com", "/pricing")

    async with AsyncTestClient(app=litestar_app) as client:
        as_device(client, owner_cookies)
        await client.post(f"/projects/{project.id}/share/", data={"label": "Client"})
        [link] = links(db_session)
        settings = await client.get(f"/projects/{project.id}/settings/sharing/")
        as_device(client, {})  # someone without an account
        shared = await client.get(f"/share/{link.token}/?range=24h")
        as_device(client, owner_cookies)
        await client.post(f"/projects/{project.id}/share/{link.id}/delete")
        as_device(client, {})
        revoked = await client.get(f"/share/{link.token}/")

    assert link.label == "Client"
    assert f"/share/{link.token}/" in settings.text
    assert shared.status_code == 200
    assert "Lab" in shared.text
    assert "/pricing" in shared.text
    assert f"/projects/{project.id}/" not in shared.text  # no owner links
    assert shared.headers["referrer-policy"] == "same-origin"
    assert "noindex" in shared.headers["x-robots-tag"]
    assert revoked.status_code == 404


async def test_filters_stay_on_the_shared_page(litestar_app, db_session, owner) -> None:
    project = make_project(db_session, owner, "example.com")
    db_session.add(ShareLink(project_id=project.id, token="t0ken", label=""))
    db_session.commit()

    async with AsyncTestClient(app=litestar_app) as client:
        response = await client.get(
            "/share/t0ken/?range=7d&add=page&value=/pricing", follow_redirects=False
        )

    assert response.headers["location"] == "/share/t0ken/?range=7d&page=%2Fpricing"


async def test_an_unknown_link(litestar_app) -> None:
    async with AsyncTestClient(app=litestar_app) as client:
        response = await client.get("/share/nothing-here/")

    assert response.status_code == 404


async def test_only_the_owner_shares(litestar_app, db_session, owner_cookies) -> None:
    stranger = User(username="s", email="s@example.com", password_hash="x")
    db_session.add(stranger)
    db_session.commit()
    theirs = make_project(db_session, stranger, "example.org")
    db_session.add(ShareLink(project_id=theirs.id, token="theirs", label=""))
    db_session.commit()
    [link] = links(db_session)

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        created = await client.post(f"/projects/{theirs.id}/share/", data={})
        revoked = await client.post(f"/projects/{theirs.id}/share/{link.id}/delete")

    assert created.status_code == revoked.status_code == 404
    assert len(links(db_session)) == 1


async def test_a_shared_table_in_full(litestar_app, db_session, owner) -> None:
    project = make_project(db_session, owner, "example.com")
    add_visit(db_session, project, "example.com", "/pricing")
    db_session.add(ShareLink(project_id=project.id, token="t0ken", label=""))
    db_session.commit()

    async with AsyncTestClient(app=litestar_app) as client:
        report = await client.get("/share/t0ken/?range=7d")
        details = await client.get("/share/t0ken/details/pages/?range=7d")
        mistyped = await client.get("/share/nope/details/pages/")

    assert 'href="details/pages/?range=7d">All pages<' in report.text
    assert details.status_code == 200
    assert details.headers["x-robots-tag"] == "noindex"
    assert '<a href="../../?range=7d&amp;page=%2Fpricing">/pricing</a>' in details.text
    assert mistyped.status_code == 404
