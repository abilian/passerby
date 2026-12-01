"""Client accounts: people who read one project's report, and belong to no
organization of its owner's."""

from __future__ import annotations

from datetime import timedelta

import pytest
from litestar.testing import AsyncTestClient
from neozen.core.authz import ScopeType
from neozen.storage.sqlalchemy.models import RoleAssignment
from sqlalchemy import func, select

from passerby.projects.models import Project
from tests.c_e2e.conftest import add_visit, as_device, make_project
from tests.images import image
from tests.organizations import give_role

pytestmark = pytest.mark.anyio


def guests(db_session) -> list[str]:
    """Who holds a role on a project, as subjects."""
    db_session.expire_all()
    return list(
        db_session.scalars(
            select(RoleAssignment.subject_id).where(
                RoleAssignment.scope_type == ScopeType.RESOURCE
            )
        )
    )


async def test_a_viewer_reads_the_report_and_nothing_else(
    litestar_app, db_session, owner, owner_cookies, client_user, client_cookies
) -> None:
    project = make_project(db_session, owner, "example.com", name="Lab")
    add_visit(db_session, project, "example.com", "/pricing")
    base = f"/projects/{project.id}/"

    async with AsyncTestClient(app=litestar_app) as client:
        as_device(client, owner_cookies)
        await client.post(base + "guests/", data={"email": "Client@Example.com "})
        settings = await client.get(base + "settings/sharing/")
        as_device(client, client_cookies)
        overview = await client.get("/dashboard/")
        report = await client.get(base + "?range=24h")
        closed = [
            (await client.get(base + page)).status_code
            for page in ("settings/", "settings/privacy/", "visits/", "filtering/")
        ]

    assert guests(db_session) == [client_user.subject_id]
    assert "client@example.com" in settings.text
    assert "Shared with you" in overview.text
    assert "Lab" in overview.text
    assert report.status_code == 200
    assert "/pricing" in report.text
    assert base + "settings/" not in report.text
    assert closed == [403, 403, 403, 403]


async def test_remove_a_viewer(
    litestar_app, db_session, owner, owner_cookies, client_user, client_cookies
) -> None:
    project = make_project(db_session, owner, "example.com")
    give_role(db_session, client_user, "viewer", project=project)
    db_session.commit()

    async with AsyncTestClient(app=litestar_app) as client:
        as_device(client, owner_cookies)
        await client.post(f"/projects/{project.id}/guests/{client_user.id}/delete")
        as_device(client, client_cookies)
        report = await client.get(f"/projects/{project.id}/")

    assert guests(db_session) == []
    assert report.status_code == 404  # a stranger again


async def test_an_email_without_an_account(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "example.com")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.post(
            f"/projects/{project.id}/guests/", data={"email": "nobody@example.com"}
        )

    assert response.status_code == 400
    assert "No account uses nobody@example.com" in response.text
    assert guests(db_session) == []


async def test_only_the_owner_adds_viewers(
    litestar_app, db_session, client_user, client_cookies, owner
) -> None:
    project = make_project(db_session, owner, "example.com")

    async with AsyncTestClient(app=litestar_app, cookies=client_cookies) as client:
        response = await client.post(
            f"/projects/{project.id}/guests/", data={"email": "client@example.com"}
        )

    assert response.status_code == 404
    assert guests(db_session) == []


async def test_deleting_a_project_removes_its_viewers(
    litestar_app, db_session, owner, owner_cookies, client_user
) -> None:
    project = make_project(db_session, owner, "example.com")
    give_role(db_session, client_user, "viewer", project=project)
    db_session.commit()

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        await client.post(f"/projects/{project.id}/delete/")

    assert guests(db_session) == []
    assert db_session.scalar(select(func.count(Project.id))) == 0


async def test_a_viewer_sees_the_projects_icon(
    litestar_app, db_session, owner, client_user, client_cookies
) -> None:
    """In the menu's "Shared with you", and on the overview."""
    project = make_project(db_session, owner, "example.com")
    project.icon, project.icon_type, project.icon_version = image(), "image/png", "v1"
    give_role(db_session, client_user, "viewer", project=project)
    db_session.commit()

    async with AsyncTestClient(app=litestar_app, cookies=client_cookies) as client:
        response = await client.get(f"/projects/{project.id}/icon/v1")

    assert response.status_code == 200
    assert response.content == image()


async def test_alerts_are_the_owners(
    litestar_app, db_session, owner, owner_cookies, client_user, client_cookies
) -> None:
    """The report and the overview show a project's alerts to its owner; a
    viewer has none to act on."""
    project = make_project(db_session, owner, "quiet.example.com", name="Quiet")
    add_visit(db_session, project, "quiet.example.com", "/", ago=timedelta(days=3))
    give_role(db_session, client_user, "viewer", project=project)
    db_session.commit()

    async with AsyncTestClient(app=litestar_app) as client:
        as_device(client, owner_cookies)
        mine = await client.get(f"/projects/{project.id}/?range=30d")
        my_overview = await client.get("/dashboard/")
        as_device(client, client_cookies)
        theirs = await client.get(f"/projects/{project.id}/?range=30d")
        their_overview = await client.get("/dashboard/")

    assert "<strong>No traffic for 3 days</strong>" in mine.text
    assert "No traffic for 3 days" not in theirs.text
    assert "No traffic for 3 days" in my_overview.text
    assert "Quiet" in their_overview.text
    assert "No traffic for 3 days" not in their_overview.text
