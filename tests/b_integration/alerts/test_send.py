"""Alerts posted to webhooks, against a real database. The chat is
httpx's mock transport: it records what is posted, or refuses it."""

from __future__ import annotations

import json
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select

from passerby.alerts.models import PostedAlert
from passerby.alerts.send import Sender, send_alerts
from passerby.config import Settings
from passerby.reporting.stats import AsyncStatsService
from tests.b_integration.conftest import NOW

pytestmark = pytest.mark.anyio

HOOK = "https://chat.example.com/hooks/abc"


class Chat:
    """A webhook's server: what it received, and whether it answers."""

    def __init__(self) -> None:
        self.received: list[str] = []
        self.down = False

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            return httpx.Response(503)
        self.received.append(json.loads(request.content)["text"])
        return httpx.Response(200)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handle))


async def run(db_session, chat: Chat, now=NOW) -> None:
    async with chat.client() as client:
        settings = Settings(
            DATABASE_URL="sqlite://", DEBUG=True, PUBLIC_URL="https://stats"
        )
        await send_alerts(
            AsyncStatsService(db_session, now), Sender(client, settings, now)
        )
    await db_session.flush()


async def test_a_problem_is_posted_once(world, db_session) -> None:
    project = await world.project("Quiet", webhook_url=HOOK)
    await world.visit(await world.site(project), NOW - timedelta(days=3))
    other = await world.project("No hook")
    await world.visit(await world.site(other), NOW - timedelta(days=3))
    chat = Chat()

    await run(db_session, chat)
    await run(db_session, chat)

    [text] = chat.received  # once, and only for the project with a webhook
    assert text.startswith("Quiet: No traffic for 3 days. Tracker removed")
    assert text.endswith(f". https://stats/projects/{project.id}/")


async def test_a_problem_that_comes_back_is_posted_again(world, db_session) -> None:
    project = await world.project("Quiet", webhook_url=HOOK)
    site = await world.site(project)
    await world.visit(site, NOW - timedelta(days=3))
    chat = Chat()

    await run(db_session, chat)
    await world.visit(site, NOW - timedelta(hours=1))  # back
    await run(db_session, chat)
    assert await db_session.scalar(select(PostedAlert)) is None
    # Silent again, two days on.
    await run(db_session, chat, NOW + timedelta(days=2))

    assert len(chat.received) == 2


async def test_a_failing_webhook_is_reported_and_retried(world, db_session) -> None:
    project = await world.project("Quiet", webhook_url=HOOK)
    await world.visit(await world.site(project), NOW - timedelta(days=3))
    chat = Chat()
    chat.down = True

    await run(db_session, chat)
    assert "503" in project.webhook_error
    assert project.webhook_failed_at == NOW
    assert await db_session.scalar(select(PostedAlert)) is None

    chat.down = False
    await run(db_session, chat)
    assert len(chat.received) == 1
    assert project.webhook_error == ""
