"""/health, for the platform's health check: the database answers, with
every migration applied."""

from __future__ import annotations

import pytest
from litestar.testing import AsyncTestClient
from sqlalchemy import text

from app.db import migration_heads

pytestmark = pytest.mark.anyio


def record_migrations(db_session, heads: frozenset[str]) -> None:
    """What `alembic upgrade` leaves in the database: the tests build the
    tables from the models, without it."""
    db_session.execute(
        text(
            "CREATE TABLE IF NOT EXISTS alembic_version "
            "(version_num VARCHAR(32) NOT NULL PRIMARY KEY)"
        )
    )
    db_session.execute(text("DELETE FROM alembic_version"))
    for head in heads:
        db_session.execute(
            text("INSERT INTO alembic_version VALUES (:head)"), {"head": head}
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
