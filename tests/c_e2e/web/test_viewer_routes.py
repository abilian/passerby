"""Client accounts: people who read a project's report without owning it."""

from __future__ import annotations

from datetime import timedelta

import pytest
from litestar.testing import AsyncTestClient
from sqlalchemy import func, select

from app.accounts.models import User
from app.projects.models import Project
from app.sharing.models import ProjectViewer
from app.web.auth.session import SessionManager
from tests.c_e2e.conftest import add_visit, as_device, make_project
from tests.images import image

pytestmark = pytest.mark.anyio


@pytest.fixture
def client_user(db_session) -> User:
    user = User(username="client", email="client@example.com", password_hash="x")
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


@pytest.fixture
def client_cookies(client_user, test_settings) -> dict[str, str]:
    cookie = SessionManager(test_settings).create_session(client_user.id)
    return {test_settings.auth_cookie_name: cookie}


def viewers(db_session) -> list[ProjectViewer]:
    db_session.expire_all()
    return list(db_session.scalars(select(ProjectViewer)))


async def test_a_viewer_reads_the_report_and_nothing_else(
    litestar_app, db_session, owner, owner_cookies, client_user, client_cookies
) -> None:
    project = make_project(db_session, owner, "example.com", name="Lab")
    add_visit(db_session, project, "example.com", "/pricing")
    base = f"/projects/{project.id}/"

    async with AsyncTestClient(app=litestar_app) as client:
        as_device(client, owner_cookies)
        await client.post(base + "viewers/", data={"email": "Client@Example.com "})
        settings = await client.get(base + "settings/sharing/")
        as_device(client, client_cookies)
        overview = await client.get("/dashboard/")
        report = await client.get(base + "?range=24h")
        closed = [
            (await client.get(base + page)).status_code
            for page in ("settings/", "settings/privacy/", "visits/", "filtering/")
        ]

    assert [v.user_id for v in viewers(db_session)] == [client_user.id]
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
    db_session.add(ProjectViewer(project_id=project.id, user_id=client_user.id))
    db_session.commit()
    [viewer] = viewers(db_session)

    async with AsyncTestClient(app=litestar_app) as client:
        as_device(client, owner_cookies)
        await client.post(f"/projects/{project.id}/viewers/{viewer.id}/delete")
        as_device(client, client_cookies)
        report = await client.get(f"/projects/{project.id}/")

    assert viewers(db_session) == []
    assert report.status_code == 404  # a stranger again


async def test_an_email_without_an_account(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "example.com")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.post(
            f"/projects/{project.id}/viewers/", data={"email": "nobody@example.com"}
        )

    assert response.status_code == 400
    assert "No account uses nobody@example.com" in response.text
    assert viewers(db_session) == []


async def test_only_the_owner_adds_viewers(
    litestar_app, db_session, client_user, client_cookies, owner
) -> None:
    project = make_project(db_session, owner, "example.com")

    async with AsyncTestClient(app=litestar_app, cookies=client_cookies) as client:
        response = await client.post(
            f"/projects/{project.id}/viewers/", data={"email": "client@example.com"}
        )

    assert response.status_code == 404
    assert viewers(db_session) == []


async def test_deleting_a_project_removes_its_viewers(
    litestar_app, db_session, owner, owner_cookies, client_user
) -> None:
    project = make_project(db_session, owner, "example.com")
    db_session.add(ProjectViewer(project_id=project.id, user_id=client_user.id))
    db_session.commit()

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        await client.post(f"/projects/{project.id}/delete/")

    assert viewers(db_session) == []
    assert db_session.scalar(select(func.count(Project.id))) == 0


async def test_a_viewer_sees_the_projects_icon(
    litestar_app, db_session, owner, client_user, client_cookies
) -> None:
    """In the menu's "Shared with you", and on the overview."""
    project = make_project(db_session, owner, "example.com")
    project.icon, project.icon_type, project.icon_version = image(), "image/png", "v1"
    db_session.add(ProjectViewer(project_id=project.id, user_id=client_user.id))
    db_session.commit()

    async with AsyncTestClient(app=litestar_app, cookies=client_cookies) as client:
        response = await client.get(f"/projects/{project.id}/icon/v1")

    assert response.status_code == 200
    assert response.content == image()


async def test_alerts_are_the_owners(
    litestar_app, db_session, owner, owner_cookies, client_user, client_cookies
) -> None:
    """The report shows a project's alerts to its owner; a viewer has no
    alert to act on."""
    project = make_project(db_session, owner, "quiet.example.com", name="Quiet")
    add_visit(db_session, project, "quiet.example.com", "/", ago=timedelta(days=3))
    db_session.add(ProjectViewer(project_id=project.id, user_id=client_user.id))
    db_session.commit()

    async with AsyncTestClient(app=litestar_app) as client:
        as_device(client, owner_cookies)
        mine = await client.get(f"/projects/{project.id}/?range=30d")
        as_device(client, client_cookies)
        theirs = await client.get(f"/projects/{project.id}/?range=30d")

    assert "<strong>No traffic for 3 days</strong>" in mine.text
    assert "No traffic for 3 days" not in theirs.text
