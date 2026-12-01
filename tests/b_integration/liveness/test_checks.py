"""Liveness checks against a real database. The watched sites are httpx's
mock transport: each answers, fails, or doesn't answer, as a test sets."""

from __future__ import annotations

import json
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select

from passerby.alerts.send import Sender, send_incidents
from passerby.config import Settings
from passerby.liveness.checks import CHECKS_KEPT, check_sites
from passerby.liveness.models import Incident, LivenessCheck
from passerby.liveness.status import uptimes
from passerby.projects.models import StatusEnum
from passerby.reporting.attention import site_problems
from passerby.text import when
from tests.b_integration.conftest import NOW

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

    assert opened.opened
    assert opened.incident.started_at == first  # from the first failure
    assert opened.incident.reason == "HTTP 503 Service Unavailable"
    assert not closed.opened
    assert closed.incident.ended_at == first + 3 * FIVE_MINUTES
    [up] = await uptimes(db_session, site.project_id, first + 3 * FIVE_MINUTES)
    assert up.availability == pytest.approx(2 * 100 / 5)
    assert up.down_since is None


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
    """Its incident stays open, since nothing checks it any more."""
    project, site = await watched(world)
    web = Web()
    web.status["www.example.com"] = 500
    await check(db_session, web, NOW)
    await check(db_session, web, NOW + FIVE_MINUTES)

    site.liveness_url = ""
    await db_session.flush()

    assert await site_problems(db_session, [project], NOW, "UTC") == []
    assert await db_session.scalar(select(Incident.ended_at)) is None
