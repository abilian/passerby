"""/health, for the platform's health check: the database answers, with
every migration applied."""

from __future__ import annotations

import pytest
from litestar.testing import AsyncTestClient
from neozen.storage.sqlalchemy.schema import SCHEMA_REVISION, VERSION_TABLE
from sqlalchemy import text

from app.db import migration_heads

pytestmark = pytest.mark.anyio


def record_migrations(
    db_session, heads: frozenset[str], neozen: str = SCHEMA_REVISION
) -> None:
    """What `abilian-analytics db upgrade` leaves in the database, ours and
    NeoZen's: the tests build the tables from the models, without it."""
    for table, revisions in (
        ("alembic_version", heads),
        (VERSION_TABLE, {neozen}),
    ):
        db_session.execute(
            text(
                f"CREATE TABLE IF NOT EXISTS {table} "
                "(version_num VARCHAR(32) NOT NULL PRIMARY KEY)"
            )
        )
        db_session.execute(text(f"DELETE FROM {table}"))
        for revision in revisions:
            db_session.execute(
                text(f"INSERT INTO {table} VALUES (:revision)"),
                {"revision": revision},
            )
    db_session.commit()


async def test_a_current_schema_is_healthy(litestar_app, db_session) -> None:
    record_migrations(db_session, migration_heads())

    async with AsyncTestClient(app=litestar_app) as client:
        response = await client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_migrations_to_apply_are_unhealthy(litestar_app, db_session) -> None:
    """A deploy whose migrations didn't run: its reports would fail."""
    record_migrations(db_session, frozenset({"an-older-one"}))

    async with AsyncTestClient(app=litestar_app) as client:
        response = await client.get("/health")

    assert response.status_code == 503
    assert response.json() == {"status": "error", "detail": "Migrations to apply"}


async def test_neozen_migrations_to_apply_are_unhealthy(
    litestar_app, db_session
) -> None:
    """NeoZen's run first, in the same deploy step: they count too."""
    record_migrations(db_session, migration_heads(), neozen="an-older-one")

    async with AsyncTestClient(app=litestar_app) as client:
        response = await client.get("/health")

    assert response.status_code == 503
