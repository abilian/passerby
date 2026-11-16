"""Notes on a project's chart: added and deleted by its owner, read by all."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from litestar.testing import AsyncTestClient
from sqlalchemy import select

from app.accounts.models import User
from app.db import utcnow
from app.reporting.models import Annotation
from app.sharing.models import ShareLink
from tests.c_e2e.conftest import add_visit, make_project

pytestmark = pytest.mark.anyio


def local_input(moment: datetime, tz: str) -> str:
    """A moment as a datetime-local field sends it, in a timezone."""
    return moment.astimezone(ZoneInfo(tz)).strftime("%Y-%m-%dT%H:%M")


async def test_add_read_and_delete_a_note(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "example.com")
    add_visit(db_session, project, "example.com", "/")
    db_session.add(ShareLink(project_id=project.id, token="t0ken", label=""))
    db_session.commit()
    report = f"/projects/{project.id}/?range=7d"
    moment = (utcnow() - timedelta(days=2)).replace(second=0, microsecond=0)

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        added = await client.post(
            f"/projects/{project.id}/annotations/",
            data={
                "at": local_input(moment, owner.timezone),
                "text": " Release 2.3 ",
                "next": report,
            },
            follow_redirects=False,
        )
        page = await client.get(report)
    async with AsyncTestClient(app=litestar_app) as client:
        shared = await client.get("/share/t0ken/?range=7d")

    note = db_session.scalars(select(Annotation)).one()
    assert added.headers["location"] == report + "#notes"
    assert (note.at.astimezone(UTC), note.text) == (moment, "Release 2.3")
    assert "Release 2.3</span>" in page.text  # in the list
    assert ': Release 2.3">▼</span>' in page.text  # on the chart
    assert "Release 2.3" in shared.text
    assert "annotations/" not in shared.text  # nothing to change there

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        await client.post(
            f"/projects/{project.id}/annotations/{note.id}/delete",
            data={"next": report},
        )
    db_session.expire_all()
    assert db_session.scalars(select(Annotation)).all() == []


@pytest.mark.parametrize(
    "data",
    [
        {"at": "", "text": "Release"},
        {"at": "yesterday", "text": "Release"},
        {"at": "2026-11-10T12:00", "text": "  "},
        {"at": "2026-11-10T12:00", "text": "x" * 201},
        {"at": "1980-01-01T00:00", "text": "Too early"},
    ],
)
async def test_a_note_needs_a_moment_and_a_text(
    litestar_app, db_session, owner, owner_cookies, data
) -> None:
    project = make_project(db_session, owner, "example.com")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.post(f"/projects/{project.id}/annotations/", data=data)

    assert response.status_code == 400
    assert db_session.scalars(select(Annotation)).all() == []


async def test_only_the_owner_adds_notes(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    stranger = User(username="s", email="s@example.com", password_hash="x")
    db_session.add(stranger)
    db_session.commit()
    theirs = make_project(db_session, stranger, "example.org")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.post(
            f"/projects/{theirs.id}/annotations/",
            data={"at": "2026-11-10T12:00", "text": "Mine now"},
        )

    assert response.status_code == 404
    assert db_session.scalars(select(Annotation)).all() == []


async def test_back_to_the_report_only(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "example.com")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.post(
            f"/projects/{project.id}/annotations/",
            data={"at": "2026-11-10T12:00", "text": "x", "next": "https://evil/"},
            follow_redirects=False,
        )

    assert response.headers["location"] == f"/projects/{project.id}/#notes"
