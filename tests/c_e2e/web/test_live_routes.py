"""The live page: a project's last 30 minutes, for its owner and viewers."""

from __future__ import annotations

from datetime import timedelta

import pytest
from litestar.testing import AsyncTestClient

from app.sharing.models import ProjectViewer
from tests.c_e2e.conftest import add_visit, as_device, make_project

pytestmark = pytest.mark.anyio


async def test_the_last_30_minutes(
    litestar_app, db_session, owner, owner_cookies, client_user, client_cookies
) -> None:
    project = make_project(db_session, owner, "*.example.com")
    add_visit(db_session, project, "a.example.com", "/now", ago=timedelta(minutes=2))
    add_visit(db_session, project, "b.example.com", "/old", ago=timedelta(hours=2))
    db_session.add(ProjectViewer(project_id=project.id, user_id=client_user.id))
    db_session.commit()
    live = f"/projects/{project.id}/live/"

    async with AsyncTestClient(app=litestar_app) as client:
        as_device(client, owner_cookies)
        report = await client.get(f"/projects/{project.id}/")
        owners = await client.get(live)
        as_device(client, client_cookies)
        viewers = await client.get(live)

    assert f'href="{live}"' in report.text  # from the menu
    assert 'data-aa-refresh="15"' in owners.text
    assert ">/now<" in owners.text
    assert "/old" not in owners.text
    assert "Latest visits" in owners.text
    assert viewers.status_code == 200
    assert ">/now<" in viewers.text
    assert "Latest visits" not in viewers.text  # the visit log is the owner's


async def test_consent_exempt_live_page(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    """Few visits are held back, and no visit is listed."""
    project = make_project(db_session, owner, "example.com")
    project.consent_exempt = True
    add_visit(db_session, project, "example.com", "/", ago=timedelta(minutes=2))
    db_session.commit()

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        page = await client.get(f"/projects/{project.id}/live/")

    assert "&lt; 10" in page.text
    assert "Latest visits" not in page.text
