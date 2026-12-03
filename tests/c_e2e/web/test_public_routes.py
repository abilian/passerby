"""A project's public pages: its status page and its images, under a key
its owner turns on and off."""

from __future__ import annotations

from datetime import timedelta

import pytest
from litestar.testing import AsyncTestClient
from sqlalchemy import select

from passerby.db import utcnow
from passerby.liveness.models import Incident, LivenessCheck
from passerby.projects.models import Project, Site
from passerby.text import DASH
from tests.c_e2e.conftest import add_visit, as_device, make_project

pytestmark = pytest.mark.anyio


def key_of(db_session, project: Project) -> str:
    db_session.expire_all()
    return db_session.get(Project, project.id).public_key


def watch(db_session, project: Project, hostname: str, *, down: bool) -> None:
    """A watched site, checked; down for the last hour, or up again after
    an hour down yesterday."""
    site = db_session.scalar(select(Site).where(Site.hostname == hostname))
    site.liveness_url = f"https://{hostname}/"
    site.created_at = utcnow() - timedelta(days=60)
    now = utcnow()
    db_session.add(LivenessCheck(site_id=site.id, checked_at=now, ok=not down))
    start = now - timedelta(hours=1 if down else 25)
    db_session.add(
        Incident(
            site_id=site.id,
            started_at=start,
            ended_at=None if down else start + timedelta(hours=1),
            reason="HTTP 503 from 10.0.0.7",
        )
    )
    db_session.commit()


async def test_turned_on_then_off(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "example.com", name="Lab")
    add_visit(db_session, project, "example.com", "/")
    for i in range(11):  # add_visit makes a site each time
        add_visit(db_session, project, f"{i}.example.com", "/")
    add_visit(db_session, project, "old.example.com", "/", ago=timedelta(days=70))
    watch(db_session, project, "example.com", down=False)

    async with AsyncTestClient(app=litestar_app) as client:
        as_device(client, owner_cookies)
        await client.post(f"/projects/{project.id}/public/")
        key = key_of(db_session, project)
        settings = await client.get(f"/projects/{project.id}/settings/sharing/")
        as_device(client, {})
        status = await client.get(f"/p/{key}/")
        uptime = await client.get(f"/p/{key}/uptime.svg")
        visits = await client.get(f"/p/{key}/visits.svg")
        card = await client.get(f"/p/{key}/card.svg")
        as_device(client, owner_cookies)
        await client.post(f"/projects/{project.id}/public/delete")
        as_device(client, {})
        closed = await client.get(f"/p/{key}/uptime.svg")

    assert f"/p/{key}/uptime.svg" in settings.text
    assert status.status_code == 200
    assert "All sites are up" in status.text
    assert "example.com" in status.text
    assert "for 1 h 00 min" in status.text
    assert "503" not in status.text  # no reason, no address
    assert "10.0.0.7" not in status.text
    assert "100.00%" in status.text  # the last 24 hours
    assert uptime.headers["content-type"].startswith("image/svg+xml")
    assert ">99.86%<" in uptime.text  # an hour in 30 days
    assert "public" in uptime.headers["cache-control"]
    assert ">13<" in visits.text
    assert ">12<" in card.text
    assert ">Lab<" in card.text
    assert "new" in card.text  # nothing the 30 days before
    assert closed.status_code == 404
    assert key_of(db_session, project) == ""


async def test_a_site_down_and_figures_held_back(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    """A consent-exempt project shows no count of a few visits."""
    project = make_project(db_session, owner, "example.com")
    add_visit(db_session, project, "example.com", "/")
    watch(db_session, project, "example.com", down=True)
    project.consent_exempt = True
    project.public_key = "k3y"
    db_session.commit()

    async with AsyncTestClient(app=litestar_app) as client:
        status = await client.get("/p/k3y/")
        uptime = await client.get("/p/k3y/uptime.svg")
        visits = await client.get("/p/k3y/visits.svg")

    assert "example.com is down" in status.text
    assert ">down<" in uptime.text
    assert ">1<" not in visits.text
    assert f">{DASH}<" in visits.text


async def test_no_key_no_page(litestar_app, db_session, owner) -> None:
    make_project(db_session, owner, "example.com")

    async with AsyncTestClient(app=litestar_app) as client:
        empty = await client.get("/p//uptime.svg")
        unknown = await client.get("/p/nope/")

    assert empty.status_code == unknown.status_code == 404


async def test_only_the_owner_turns_them_on(litestar_app, db_session, owner) -> None:
    project = make_project(db_session, owner, "example.com")

    async with AsyncTestClient(app=litestar_app) as client:
        await client.post(f"/projects/{project.id}/public/", follow_redirects=False)

    assert key_of(db_session, project) == ""
