"""Every page passes the design system's document checks (outline, landmarks)."""

from __future__ import annotations

from pathlib import Path

import pytest
from abilian_ds.lint import check_document
from litestar.testing import AsyncTestClient

from passerby.projects.models import ProjectLabel
from passerby.sharing.models import ShareLink
from tests.c_e2e.conftest import add_visit, as_device, make_project

pytestmark = pytest.mark.anyio


async def test_every_page_passes_the_document_checks(
    litestar_app, db_session, admin, admin_cookies
) -> None:
    project = make_project(db_session, admin, "example.com", name="Lab")
    add_visit(db_session, project, "example.com", "/pricing")
    db_session.add(ProjectLabel(project_id=project.id, name="Clients"))
    db_session.commit()
    p = f"/projects/{project.id}"
    signed_in = [
        "/dashboard/",
        "/dashboard/?label=Clients",
        "/dashboard/?label=Nothing",
        "/account/",
        "/admin/health/",
        "/admin/rules/",
        "/admin/users/",
        "/projects/unclaimed/",
        "/projects/create/",
        "/projects/search/?q=nowhere",
        f"{p}/",
        f"{p}/details/pages/",
        f"{p}/details/engagement/",
        f"{p}/details/languages/",
        f"{p}/flow/?page=%2Fpricing",
        f"{p}/live/",
        f"{p}/filtering/",
        f"{p}/settings/",
        f"{p}/settings/tracking/",
        f"{p}/settings/privacy/",
        f"{p}/settings/alerts/",
        f"{p}/settings/sharing/",
        f"{p}/visits/",
    ]

    async with AsyncTestClient(app=litestar_app) as client:
        as_device(client, admin_cookies)
        await client.post(f"{p}/share/", data={"label": "Client"})
        token = db_session.query(ShareLink).one().token
        pages = {route: await client.get(route) for route in signed_in}
        as_device(client, {})
        for route in [
            "/",
            "/auth/login",
            "/demo/",
            f"/share/{token}/",
            f"/share/{token}/details/pages/",
            f"/share/{token}/flow/?page=%2Fpricing",
        ]:
            pages[route] = await client.get(route)
        missing = await client.get("/share/nothing/")

    for route, page in pages.items():
        assert page.status_code == 200, route
        assert check_document(Path(route), page.text) == [], route
    assert missing.status_code == 404
    assert check_document(Path("error"), missing.text) == []
