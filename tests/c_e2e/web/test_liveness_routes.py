"""Watching a site from the settings, and its uptime on the report."""

from __future__ import annotations

from datetime import timedelta

import pytest
from litestar.testing import AsyncTestClient
from sqlalchemy import select

from passerby.db import utcnow
from passerby.liveness.models import Incident, LivenessCheck
from passerby.projects.models import Project, Site
from tests.c_e2e.conftest import add_visit, make_project

pytestmark = pytest.mark.anyio


def site_of(db_session, hostname: str) -> Site:
    db_session.expire_all()
    return db_session.scalar(select(Site).where(Site.hostname == hostname))


async def test_watch_a_site_on_its_own_hostname_only(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "example.com")
    add_visit(db_session, project, "example.com", "/")
    site = site_of(db_session, "example.com")
    watch = f"/projects/{project.id}/sites/{site.id}/watch/"

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        elsewhere = await client.post(watch, data={"url": "http://localhost:5432/"})
        sideways = await client.post(watch, data={"url": "ftp://example.com/"})
        await client.post(watch, data={"url": "https://example.com/health"})
        settings = await client.get(f"/projects/{project.id}/settings/monitoring/")

    assert (elsewhere.status_code, sideways.status_code) == (400, 400)
    assert "Give an http or https address on example.com." in elsewhere.text
    assert (
        site_of(db_session, "example.com").liveness_url == "https://example.com/health"
    )
    assert "<td>https://example.com/health</td>" in settings.text
    assert "Waiting for the first check" in settings.text

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        await client.post(f"/projects/{project.id}/sites/{site.id}/unwatch/")
    assert site_of(db_session, "example.com").liveness_url == ""


async def test_monitor_a_site_without_the_snippet(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "*.lab.example")
    make_project(db_session, owner, "shop.example", name="Shop")
    monitor = f"/projects/{project.id}/monitor/"

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        added = await client.post(
            monitor,
            data={"url": "https://www.docs.lab.example/health"},
            follow_redirects=False,
        )
        theirs = await client.post(monitor, data={"url": "https://shop.example/"})
        nobody = await client.post(monitor, data={"url": "http://localhost:5432/"})

    assert added.status_code in {302, 303}
    site = site_of(db_session, "docs.lab.example")  # created, `www.` folded
    assert (site.project_id, site.liveness_url) == (
        project.id,
        "https://www.docs.lab.example/health",
    )
    assert (theirs.status_code, nobody.status_code) == (400, 400)
    assert "on one of the project's hostnames" in theirs.text
    assert site_of(db_session, "shop.example") is None  # Shop's: not added here


async def test_the_report_shows_uptime_and_incidents(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "example.com")
    add_visit(db_session, project, "example.com", "/")
    site = site_of(db_session, "example.com")
    site.liveness_url = "https://example.com/"
    now = utcnow()
    for minutes, ok in [(15, True), (10, False), (5, False)]:
        db_session.add(
            LivenessCheck(
                site_id=site.id,
                checked_at=now - timedelta(minutes=minutes),
                ok=ok,
                response_ms=120 if ok else None,
                reason="" if ok else "HTTP 502 Bad Gateway",
            )
        )
    db_session.add(
        Incident(
            site_id=site.id,
            started_at=now - timedelta(minutes=10),
            reason="HTTP 502 Bad Gateway",
        )
    )
    db_session.commit()

    project_id = project.id
    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        report = await client.get(f"/projects/{project.id}/?range=24h")
        settings = await client.get(f"/projects/{project.id}/settings/monitoring/")
        deleted = await client.post(
            f"/projects/{project.id}/delete/", follow_redirects=False
        )

    assert 'id="uptime"' in report.text
    assert "33.33%" in report.text  # one check of three answered
    assert "120 ms" in report.text
    assert "Down since" in report.text
    assert "example.com down, still (HTTP 502 Bad Gateway)" in report.text  # chart
    assert "<strong>example.com is down</strong>" in report.text  # the alert
    assert "Still down" in settings.text  # the history, with its reason
    assert "<td>HTTP 502 Bad Gateway</td>" in settings.text
    assert deleted.status_code in {302, 303}
    db_session.expire_all()
    assert db_session.get(Project, project_id) is None
    assert db_session.scalars(select(LivenessCheck)).all() == []
