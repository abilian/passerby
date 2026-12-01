"""Saved segments: named filters, saved and removed by a project's owner,
applied by all who read its report."""

from __future__ import annotations

import pytest
from litestar.testing import AsyncTestClient
from sqlalchemy import select

from passerby.reporting.models import Segment
from passerby.sharing.models import ShareLink
from tests.c_e2e.conftest import add_visit, as_device, make_project
from tests.organizations import give_role

pytestmark = pytest.mark.anyio


async def test_save_apply_and_remove_a_segment(
    litestar_app, db_session, owner, owner_cookies, client_user, client_cookies
) -> None:
    project = make_project(db_session, owner, "*.example.com")
    add_visit(db_session, project, "a.example.com", "/", country="FR")
    give_role(db_session, client_user, "viewer", project=project)
    db_session.add(ShareLink(project_id=project.id, token="t0ken", label=""))
    db_session.commit()
    p = f"/projects/{project.id}"
    apply = 'href="?range=30d&amp;country=FR">French visitors</a>'

    async with AsyncTestClient(app=litestar_app) as client:
        as_device(client, owner_cookies)
        filtered = await client.get(f"{p}/?country=FR")
        saved = await client.post(
            f"{p}/segments/",
            data={"name": " French visitors ", "country": "FR", "range": "7d"},
            follow_redirects=False,
        )
        unfiltered = await client.post(f"{p}/segments/", data={"name": "All"})
        owners = await client.get(f"{p}/?page=%2F")
        settings = await client.get(f"{p}/settings/tracking/")
        as_device(client, client_cookies)
        viewers = await client.get(f"{p}/?country=FR")
        [segment] = db_session.scalars(select(Segment)).all()
        kept = (segment.name, segment.filters)
        removed_by_viewer = await client.post(f"{p}/segments/{segment.id}/delete")
        as_device(client, {})
        shared = await client.get("/share/t0ken/")
        as_device(client, owner_cookies)
        await client.post(f"{p}/segments/{segment.id}/delete")
        db_session.expire_all()
        left = db_session.scalars(select(Segment)).all()

    assert "Save these filters as" in filtered.text
    assert saved.headers["location"] == f"{p}/?country=FR"
    assert kept == ("French visitors", {"country": "FR"})
    assert unfiltered.status_code == 400
    # Chosen, it replaces the filters in place.
    assert apply in owners.text
    assert 'French visitors</strong> <span class="abl-muted">country</span>' in (
        settings.text
    )
    assert 'aria-current="true">French visitors</a>' in viewers.text
    assert "Save these filters as" not in viewers.text
    assert removed_by_viewer.status_code >= 400
    assert ">French visitors</a>" in shared.text
    assert left == []
