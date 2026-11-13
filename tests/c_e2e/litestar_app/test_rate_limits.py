"""Rate limits: per client address, apart for hits and passwords, and the
same for every worker."""

from __future__ import annotations

import pytest
from litestar.testing import AsyncTestClient

from app.litestar_app.forms import PASSWORD_ATTEMPTS
from tests.c_e2e.conftest import create_test_app

pytestmark = pytest.mark.anyio

LIMIT = PASSWORD_ATTEMPTS.rate_limit[1]
WRONG = {"email": "nobody@example.com", "password": "wrong"}


def at(address: str) -> dict[str, str]:
    """A request from this client, as the proxy forwards it."""
    return {"x-forwarded-for": address}


async def attempt(client, address: str) -> int:
    response = await client.post("/auth/login", data=WRONG, headers=at(address))
    return response.status_code


async def test_password_attempts_count_per_client(litestar_app) -> None:
    """Not per connection: behind the proxy, every client has its address."""
    async with AsyncTestClient(app=litestar_app) as client:
        for _ in range(LIMIT):
            await attempt(client, "198.51.100.1")

        assert await attempt(client, "198.51.100.1") == 429
        assert await attempt(client, "198.51.100.2") != 429


async def test_hits_dont_use_up_password_attempts(litestar_app) -> None:
    async with AsyncTestClient(app=litestar_app) as client:
        for _ in range(LIMIT + 1):
            await client.post("/t", content="{}", headers=at("198.51.100.1"))

        assert await attempt(client, "198.51.100.1") != 429


async def test_workers_share_the_counts(db_session, test_settings) -> None:
    """Two apps, as two workers: half the attempts each, then refused."""
    first, second = create_test_app(test_settings), create_test_app(test_settings)

    async with (
        AsyncTestClient(app=first) as one,
        AsyncTestClient(app=second) as two,
    ):
        for i in range(LIMIT):
            await attempt(one if i % 2 else two, "198.51.100.1")

        assert await attempt(one, "198.51.100.1") == 429
        assert await attempt(two, "198.51.100.1") == 429
