"""When the watched sites' domain names expire, asked of a registry that
is httpx's mock transport, against a real database."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from passerby.liveness.domains import BOOTSTRAP, check_domains
from passerby.reporting.attention import site_problems
from tests.b_integration.conftest import NOW
from tests.b_integration.liveness.test_checks import watched

pytestmark = pytest.mark.anyio

REGISTRY = "https://rdap.registry.example/v1/"
EXPIRES = "2026-07-01T04:00:00Z"


class Registry:
    """IANA's bootstrap file, and a registry of .com that knows
    example.com alone; `down` makes it fail."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.down = False

    def handle(self, request: httpx.Request) -> httpx.Response:
        if str(request.url) == BOOTSTRAP:
            return httpx.Response(200, json={"services": [[["com"], [REGISTRY]]]})
        self.asked.append(request.url.path)
        if self.down:
            return httpx.Response(503)
        if request.url.path == "/v1/domain/example.com":
            events = [
                {"eventAction": "registration", "eventDate": "2001-01-01T00:00:00Z"},
                {"eventAction": "expiration", "eventDate": EXPIRES},
            ]
            return httpx.Response(200, json={"events": events})
        return httpx.Response(404)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handle))


async def run(db_session, registry: Registry) -> None:
    async with registry.client() as client:
        await check_domains(db_session, client)
    await db_session.flush()


async def test_the_registered_name_is_the_first_known(world, db_session) -> None:
    """www.example.com isn't registered: example.com is. A site of a TLD
    without RDAP, or an address, has no date."""
    project, site = await watched(world, "www.example.com")
    _, other = await watched(world, "shop.example.org")
    registry = Registry()

    await run(db_session, registry)

    assert site.domain_expires_at == datetime(2026, 7, 1, 4, 0, tzinfo=UTC)
    assert registry.asked == ["/v1/domain/www.example.com", "/v1/domain/example.com"]
    assert other.domain_expires_at is None
    [(_, problem)] = await site_problems(db_session, [project], NOW, "UTC")
    assert problem.kind == "domain"
    assert problem.title == "www.example.com: domain name expires in 15 days"


async def test_a_registry_down_leaves_the_date_as_it_was(world, db_session) -> None:
    _, site = await watched(world, "www.example.com")
    registry = Registry()
    await run(db_session, registry)
    registry.down = True

    await run(db_session, registry)

    assert site.domain_expires_at == datetime(2026, 7, 1, 4, 0, tzinfo=UTC)


async def test_a_domain_far_from_expiring_is_no_problem(world, db_session) -> None:
    project, site = await watched(world)
    site.domain_expires_at = NOW + timedelta(days=90)
    await db_session.flush()

    assert await site_problems(db_session, [project], NOW, "UTC") == []
