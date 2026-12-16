"""Liveness checks against a real database. The watched sites are httpx's
mock transport: each answers, fails, or doesn't answer, as a test sets."""

from __future__ import annotations

import asyncio
import json
import os
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from passerby.alerts.send import Sender, send_incidents
from passerby.config import Settings
from passerby.liveness.checks import CHECKS_KEPT, REMINDERS, check_sites
from passerby.liveness.models import Incident, LivenessCheck
from passerby.liveness.status import uptimes
from passerby.organizations.members import Members
from passerby.projects.models import Project, StatusEnum
from passerby.reporting.attention import site_problems
from passerby.text import when
from passerby.web.routes.projects import delete_project
from tests.b_integration.conftest import NOW, World

SETTINGS = Settings(DATABASE_URL="sqlite://", DEBUG=True)

pytestmark = pytest.mark.anyio

FIVE_MINUTES = timedelta(minutes=5)


class Web:
    """The watched sites: each host's answer, by status (None: no answer)."""

    def __init__(self) -> None:
        self.status: dict[str, int | None] = {}
        self.requested: list[str] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requested.append(request.url.host)
        status = self.status.get(request.url.host, 200)
        if status is None:
            msg = "timed out"
            raise httpx.ConnectTimeout(msg, request=request)
        return httpx.Response(status)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handle))


async def watched(world, hostname: str = "www.example.com", **fields):
    project = await world.project(**fields)
    site = await world.site(project, hostname)
    site.liveness_url = f"http://{hostname}/"
    await world.db.flush()
    return project, site


async def check(db_session, web: Web, now):
    async with web.client() as client:
        changes = await check_sites(db_session, client, now)
    await db_session.flush()
    return changes


async def test_two_failures_open_an_incident_one_success_closes_it(
    world, db_session
) -> None:
    _, site = await watched(world)
    web = Web()

    assert await check(db_session, web, NOW) == []
    web.status["www.example.com"] = 503
    first = NOW + FIVE_MINUTES
    assert await check(db_session, web, first) == []  # one failure: not yet
    [opened] = await check(db_session, web, first + FIVE_MINUTES)
    assert await check(db_session, web, first + 2 * FIVE_MINUTES) == []
    web.status["www.example.com"] = 200
    [closed] = await check(db_session, web, first + 3 * FIVE_MINUTES)

    assert opened.event == "down"
    assert opened.incident.started_at == first  # from the first failure
    assert opened.incident.reason == "HTTP 503 Service Unavailable"
    assert closed.event == "up"
    assert closed.incident.ended_at == first + 3 * FIVE_MINUTES
    [up] = await uptimes(db_session, [site.project_id], first + 3 * FIVE_MINUTES)
    assert up.availability == pytest.approx(2 * 100 / 5)
    assert up.down_since is None


async def test_a_site_still_down_is_told_again_after_a_day_and_two(
    world, db_session
) -> None:
    await watched(world)
    web = Web()
    web.status["www.example.com"] = 503
    await check(db_session, web, NOW)
    [opened] = await check(db_session, web, NOW + FIVE_MINUTES)

    told = []
    at = NOW + FIVE_MINUTES
    while at < NOW + 3 * REMINDERS[-1]:
        at += FIVE_MINUTES
        told += [(c.event, at) for c in await check(db_session, web, at)]

    assert told == [
        ("still-down", NOW + REMINDERS[0]),
        ("still-down", NOW + REMINDERS[1]),
    ]
    assert opened.incident.reminders == len(REMINDERS)


async def test_no_answer_is_a_failure(world, db_session) -> None:
    await watched(world)
    web = Web()
    web.status["www.example.com"] = None

    await check(db_session, web, NOW)

    found = (await db_session.scalars(select(LivenessCheck))).one()
    assert (found.ok, found.status) == (False, None)
    assert found.reason.startswith("no answer within")


async def test_only_watched_live_sites_are_checked(world, db_session) -> None:
    await watched(world, "watched.example.com")
    _, archived = await watched(world, "archived.example.com")
    archived.archived_at = NOW
    await watched(world, "inactive.example.com", status=StatusEnum.ARCHIVED)
    project = await world.project()
    await world.site(project, "unwatched.example.com")
    web = Web()

    await check(db_session, web, NOW)

    assert web.requested == ["watched.example.com"]


async def test_old_checks_go(world, db_session) -> None:
    await watched(world)
    web = Web()

    await check(db_session, web, NOW - CHECKS_KEPT - FIVE_MINUTES)
    await check(db_session, web, NOW)

    assert len((await db_session.scalars(select(LivenessCheck))).all()) == 1


async def test_incidents_on_the_bell_and_the_webhook(world, db_session) -> None:
    project, _ = await watched(world, webhook_url="https://chat/hook")
    web = Web()
    web.status["www.example.com"] = 500
    await check(db_session, web, NOW)
    changes = await check(db_session, web, NOW + FIVE_MINUTES)
    posts: list[str] = []

    def chat(request: httpx.Request) -> httpx.Response:
        posts.append(json.loads(request.content)["text"])
        return httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(chat)) as client:
        sender = Sender(client, Settings(DATABASE_URL="sqlite://", DEBUG=True), NOW)
        await send_incidents(db_session, sender, changes)
    [(_, problem)] = await site_problems(db_session, [project], NOW, "UTC")

    since = when(NOW, "UTC")
    assert posts == [
        f"www.example.com is down since {since}: HTTP 500 Internal Server Error."
    ]
    assert (problem.kind, problem.site) == ("down", "www.example.com")
    assert problem.key(project.id) == f"{project.id}:down:www.example.com"
    assert await db_session.scalar(select(Incident.reason)) == (
        "HTTP 500 Internal Server Error"
    )


async def test_a_certificate_about_to_expire_is_a_problem(world, db_session) -> None:
    project, site = await watched(world)
    db_session.add(
        LivenessCheck(
            site_id=site.id,
            checked_at=NOW,
            ok=True,
            cert_expires_at=NOW + timedelta(days=5),
        )
    )
    await db_session.flush()

    [(_, problem)] = await site_problems(db_session, [project], NOW, "UTC")

    assert problem.kind == "certificate"
    assert problem.title == "www.example.com: certificate expires in 5 days"


async def test_a_certificate_read_once_stays_until_read_again(
    world, db_session
) -> None:
    """A check that couldn't read it (the site down a moment) doesn't make
    the problem vanish, to be sent again when it comes back."""
    project, site = await watched(world)
    expires = NOW + timedelta(days=5)
    db_session.add_all([
        LivenessCheck(site_id=site.id, checked_at=NOW, ok=True, cert_expires_at=expires),
        LivenessCheck(site_id=site.id, checked_at=NOW + FIVE_MINUTES, ok=False),
    ])  # fmt: skip
    await db_session.flush()

    problems = await site_problems(db_session, [project], NOW + FIVE_MINUTES, "UTC")

    assert [problem.kind for _, problem in problems] == ["certificate"]


async def test_a_site_no_longer_watched_is_not_down(world, db_session) -> None:
    """Its incident ends at the next round, unannounced: nothing checks it
    any more, so the report doesn't show it down for good."""
    project, site = await watched(world)
    web = Web()
    web.status["www.example.com"] = 500
    await check(db_session, web, NOW)
    await check(db_session, web, NOW + FIVE_MINUTES)

    site.liveness_url = ""
    await db_session.flush()
    assert await site_problems(db_session, [project], NOW, "UTC") == []
    assert await check(db_session, web, NOW + 2 * FIVE_MINUTES) == []

    assert await db_session.scalar(select(Incident.ended_at)) == (
        NOW + 2 * FIVE_MINUTES
    )


async def test_a_failure_from_before_a_pause_is_not_the_first_of_two(
    world, db_session
) -> None:
    """Watched again after a spell, a site's first failure opens nothing:
    the one before the spell doesn't count."""
    _, site = await watched(world)
    web = Web()
    web.status["www.example.com"] = 500
    await check(db_session, web, NOW)
    site.liveness_url = ""
    await db_session.flush()
    await check(db_session, web, NOW + FIVE_MINUTES)
    site.liveness_url = "http://www.example.com/"
    await db_session.flush()

    later = NOW + 3 * FIVE_MINUTES
    assert await check(db_session, web, later) == []
    [opened] = await check(db_session, web, later + FIVE_MINUTES)

    assert opened.incident.started_at == later


POSTGRESQL_ONLY = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL", "").startswith("postgresql"),
    reason="SQLite has one writer at a time: the race is PostgreSQL's",
)


async def committed_project(engine) -> Project:
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        project, _ = await watched(await World.of(db))
        await db.commit()
    return project


async def delete(db, project: Project) -> None:
    await delete_project(
        db, Members(db, SETTINGS), await db.get_one(Project, project.id)
    )


async def left(engine, project: Project) -> tuple[int, Project | None]:
    async with async_sessionmaker(engine)() as db:
        checks = await db.scalar(select(func.count()).select_from(LivenessCheck))
        return checks or 0, await db.get(Project, project.id)


@POSTGRESQL_ONLY
async def test_a_project_deleted_during_a_round_of_checks(engine) -> None:
    """The deletion waits for the round, then deletes its checks too: they
    don't slip in between the deletes and fail the site's."""
    project = await committed_project(engine)
    asked, release = asyncio.Event(), asyncio.Event()

    async def held(request: httpx.Request) -> httpx.Response:
        asked.set()
        await release.wait()
        return httpx.Response(503)

    session = async_sessionmaker(engine, expire_on_commit=False)
    async with (
        session() as checking,
        session() as deleting,
        httpx.AsyncClient(transport=httpx.MockTransport(held)) as client,
    ):
        checks = asyncio.create_task(check_sites(checking, client, NOW))
        await asyncio.wait_for(asked.wait(), 5)
        deletion = asyncio.create_task(delete(deleting, project))
        waiting = not (await asyncio.wait([deletion], timeout=0.5))[0]
        release.set()
        # Without the locks, the round's checks would wait for the deletion
        # of their site, which waits to commit: a timeout, not a hang.
        await asyncio.wait_for(checks, 5)
        await checking.commit()
        await deletion
        await deleting.commit()

    assert waiting
    assert await left(engine, project) == (0, None)


@POSTGRESQL_ONLY
async def test_a_round_of_checks_during_a_project_deletion(engine) -> None:
    """The round waits for the deletion, then leaves the project's sites out."""
    project = await committed_project(engine)
    web = Web()

    session = async_sessionmaker(engine, expire_on_commit=False)
    async with session() as checking, session() as deleting, web.client() as client:
        await delete(deleting, project)
        checks = asyncio.create_task(check_sites(checking, client, NOW))
        waiting = not (await asyncio.wait([checks], timeout=0.5))[0]
        await deleting.commit()
        assert await checks == []
        await checking.commit()

    assert waiting
    assert web.requested == []
    assert await left(engine, project) == (0, None)
