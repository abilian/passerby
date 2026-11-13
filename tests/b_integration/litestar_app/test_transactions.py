"""One transaction per request: committed when the handler succeeded, before
the response goes out; rolled back otherwise."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator  # noqa: TC003 - Dishka reads it at runtime
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

import pytest
from advanced_alchemy.base import UUIDAuditBase
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.litestar import (
    FromDishka,
    LitestarProvider,
    inject,
    setup_dishka,
)
from litestar import Litestar, post
from litestar.exceptions import ClientException
from litestar.params import FromPath  # noqa: TC002 - Litestar reads it at runtime
from litestar.testing import AsyncTestClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.litestar_app.config import Settings
from app.litestar_app.di import DatabaseProvider
from app.litestar_app.transactions import RequestScopeMiddleware, commit_on_success
from app.models.auth import User

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.ext.asyncio import AsyncEngine

pytestmark = pytest.mark.anyio


@post("/add/{email:str}", status_code=200)
@inject
async def add(email: FromPath[str], db: FromDishka[AsyncSession]) -> None:
    db.add(User(username=email, email=email, password_hash="x"))  # not flushed


@post("/add-then-fail/{email:str}")
@inject
async def add_then_fail(email: FromPath[str], db: FromDishka[AsyncSession]) -> None:
    db.add(User(username=email, email=email, password_hash="x"))
    await db.flush()
    raise ClientException(detail="No")


class Sessions(Provider):
    """The app's own engine: asyncpg connections belong to the event loop
    that opened them, and the test client runs the app in another."""

    scope = Scope.APP

    def __init__(self, url: str) -> None:
        super().__init__()
        self.url = url

    @provide
    async def factory(self) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
        engine = create_async_engine(self.url)
        yield async_sessionmaker(engine, expire_on_commit=False)
        await engine.dispose()


@pytest.fixture
async def engine(tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    """The app and the test each have their own connections: a file, not
    :memory:, on SQLite."""
    url = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{tmp_path}/t.sqlite3"
    url = Settings(DATABASE_URL=url, DEBUG=True, _env_file=None).async_database_url
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(UUIDAuditBase.metadata.drop_all)
        await conn.run_sync(UUIDAuditBase.metadata.create_all)
    yield engine
    async with engine.begin() as conn:
        await conn.run_sync(UUIDAuditBase.metadata.drop_all)
    await engine.dispose()


@asynccontextmanager
async def close_container(app: Litestar) -> AsyncIterator[None]:
    yield
    await app.state.dishka_container.close()


@pytest.fixture
def app(engine: AsyncEngine) -> Litestar:
    app = Litestar(
        route_handlers=[add, add_then_fail],
        lifespan=[close_container],
        middleware=[RequestScopeMiddleware],
        after_request=commit_on_success,
    )
    container = make_async_container(
        Sessions(engine.url.render_as_string(hide_password=False)),
        DatabaseProvider(),
        LitestarProvider(),
    )
    setup_dishka(container, app)
    return app


async def users(engine: AsyncEngine) -> int:
    async with AsyncSession(engine) as session:
        return await session.scalar(select(func.count()).select_from(User)) or 0


async def test_a_successful_request_is_committed(app, engine) -> None:
    async with AsyncTestClient(app=app) as client:
        response = await client.post("/add/a@example.com")

    assert response.status_code == 200
    assert await users(engine) == 1


async def test_a_failed_request_is_rolled_back(app, engine) -> None:
    async with AsyncTestClient(app=app) as client:
        response = await client.post("/add-then-fail/a@example.com")

    assert response.status_code == 400
    assert await users(engine) == 0


async def test_a_failed_commit_is_an_error_not_a_success(app, engine) -> None:
    """The same email twice: the commit fails, before the response is sent."""
    async with AsyncTestClient(app=app) as client:
        await client.post("/add/a@example.com")
        response = await client.post("/add/a@example.com")

    assert response.status_code == 500
    assert await users(engine) == 1
