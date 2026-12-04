"""The migrations must build exactly the schema the models describe, and keep
what the database holds."""

from __future__ import annotations

import os
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

import pytest
from advanced_alchemy.types import GUID, DateTimeUTC
from alembic import command
from sqlalchemy import column, create_engine, make_url, table, text

from passerby.accounts.roles import ROLE_ROWS
from passerby.config import get_settings
from passerby.db import alembic_config

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

    from sqlalchemy import Connection, Engine
    from sqlalchemy.types import TypeEngine

ANN, BOB, CY, LAB = (UUID(int=n) for n in (1, 2, 3, 4))


@contextmanager
def database_beside(server: str) -> Generator[str]:
    """A PostgreSQL database beside the test one, for one test: its URL."""
    admin = create_engine(server, isolation_level="AUTOCOMMIT")
    name = f"{make_url(server).database}_migrations"
    with admin.connect() as db:
        db.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        db.execute(text(f'CREATE DATABASE "{name}"'))
    try:
        yield make_url(server).set(database=name).render_as_string(hide_password=False)
    finally:
        with admin.connect() as db:
            db.execute(text(f'DROP DATABASE "{name}"'))
        admin.dispose()


@pytest.fixture
def engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[Engine]:
    """A database of its own, that Alembic migrates: a SQLite file, or with
    TEST_DATABASE_URL, a PostgreSQL database made for the test beside it."""
    with ExitStack() as stack:
        server = os.environ.get("TEST_DATABASE_URL")
        url = (
            stack.enter_context(database_beside(server))
            if server
            else f"sqlite:///{tmp_path / 'db.sqlite3'}"
        )
        monkeypatch.setenv("DATABASE_URL", url)
        monkeypatch.setenv("DEBUG", "true")
        get_settings.cache_clear()
        engine = create_engine(url)
        yield engine
        engine.dispose()
        get_settings.cache_clear()


def test_migrations_match_the_models(engine: Engine) -> None:
    """Fails when a model changed without a migration: run
    `alembic revision --autogenerate` then."""
    config = alembic_config()
    command.upgrade(config, "head")  # NeoZen's first: ours need them
    command.check(config)
    command.downgrade(config, "base")


BEFORE_ORGANIZATIONS = "7c3d9e21f0ab"


# How a row's values are stored, where their type doesn't say it.
STORED: dict[type, TypeEngine[Any]] = {
    UUID: GUID(length=16),
    datetime: DateTimeUTC(timezone=True),
}


def uuid(stored: UUID | bytes) -> UUID:
    """A UUID as read without its column's type: PostgreSQL's own type, or
    the 16 bytes SQLite keeps."""
    return stored if isinstance(stored, UUID) else UUID(bytes=stored)


def insert(db: Connection, into: str, **values: object) -> None:
    columns = [column(key, STORED.get(type(value))) for key, value in values.items()]
    db.execute(table(into, *columns).insert().values(**values))


def populated(engine: Engine) -> None:
    """As 0.7 keeps them: Ann is an administrator and owns the project, which
    Bob reads; Cy is staff."""
    now = datetime.now(UTC)
    stamps = {"created_at": now, "updated_at": now}
    with engine.begin() as db:
        for user_id, name in ((ANN, "ann"), (BOB, "bob"), (CY, "cy")):
            insert(
                db, "subjects", id=f"s-{name}", email=f"{name}@example.com",
                is_active=True, is_verified=False, totp_enabled=False, **stamps,
            )  # fmt: skip
            insert(
                db, "user", id=user_id, subject_id=f"s-{name}", username=name,
                timezone="UTC", **stamps,
            )  # fmt: skip
        for name, role in (("ann", "builtin:superuser"), ("cy", "analytics:staff")):
            insert(
                db, "role_assignments", id=f"a-{name}", subject_id=f"s-{name}",
                role_id=role, scope_type="GLOBAL", granted_at=now,
            )  # fmt: skip
        insert(
            db, "project", id=LAB, name="Lab", owner_id=ANN,
            status="active", respect_dnt=True, ignored_ips="", blocked_countries="",
            **stamps,
        )  # fmt: skip
        insert(
            db, "project_viewer", id=uuid4(), project_id=LAB,
            user_id=BOB, **stamps,
        )  # fmt: skip


def assignments(engine: Engine) -> set[tuple[str, str, str, str | None]]:
    """Who holds which role, and where: an organization's name, or a kind of
    resource and its id."""
    with engine.connect() as db:
        names = {
            row.id: row.name
            for row in db.execute(text("select id, name from organizations"))
        }
        rows = db.execute(
            text(
                "select subject_id, role_id, scope_type, scope_id, resource_type"
                " from role_assignments"
            )
        ).all()
    return {
        (who, role, scope, f"{kind} {place}" if kind else names.get(place))
        for who, role, scope, place, kind in rows
    }


def test_organizations_take_the_projects_over(engine: Engine) -> None:
    """Every account gets an organization, which owns its projects; a viewer
    keeps reading, and an administrator administers, and reads no more than
    before. And back."""
    config = alembic_config()
    command.upgrade(config, BEFORE_ORGANIZATIONS)
    populated(engine)

    command.upgrade(config, "head")

    owner = "builtin:organization:owner"
    assert assignments(engine) == {
        ("s-ann", "analytics:administrator", "GLOBAL", None),
        ("s-cy", "analytics:staff", "GLOBAL", None),
        ("s-ann", owner, "ORGANIZATION", "ann"),
        ("s-bob", owner, "ORGANIZATION", "bob"),
        ("s-cy", owner, "ORGANIZATION", "cy"),
        ("s-bob", "analytics:viewer", "RESOURCE", f"project {LAB}"),
    }
    with engine.connect() as db:
        owned = db.execute(
            text(
                "select p.name, o.name, m.subject_id from project p"
                " join organizations o on o.id = p.organization_id"
                " join organization_memberships m on m.organization_id = o.id"
            )
        ).all()
        stored = {row.name: row for row in db.execute(text("select * from roles"))}
    assert owned == [("Lab", "ann", "s-ann")]
    # What the migration wrote is what the code reads.
    for row in ROLE_ROWS:
        kept = stored[row["name"]]
        assert (kept.id, bool(kept.is_system)) == (row["id"], row["is_system"])
        assert set(kept.permissions.split(",")) == set(row["permissions"].split(","))

    command.downgrade(config, BEFORE_ORGANIZATIONS)

    with engine.connect() as db:
        project = db.execute(text("select owner_id from project")).scalar_one()
        viewers = db.execute(text("select project_id, user_id from project_viewer"))
        assert (uuid(project), [tuple(map(uuid, row)) for row in viewers]) == (
            ANN,
            [(LAB, BOB)],
        )
    assert assignments(engine) == {
        ("s-ann", "builtin:superuser", "GLOBAL", None),
        ("s-cy", "analytics:staff", "GLOBAL", None),
    }

    command.upgrade(config, "head")  # once more: nothing was left behind
    assert len(assignments(engine)) == 6


def test_webhooks_already_set_get_a_secret(engine: Engine) -> None:
    config = alembic_config()
    command.upgrade(config, BEFORE_ORGANIZATIONS)
    populated(engine)
    with engine.begin() as db:
        db.execute(text("update project set webhook_url = 'https://chat.example/h'"))
        insert(
            db, "project", id=uuid4(), name="Quiet", owner_id=ANN, status="active",
            respect_dnt=True, ignored_ips="", blocked_countries="",
            created_at=datetime.now(UTC), updated_at=datetime.now(UTC),
        )  # fmt: skip

    command.upgrade(config, "head")

    with engine.connect() as db:
        rows = db.execute(text("select name, webhook_secret from project"))
        secrets = dict(rows.tuples().all())
    assert secrets["Lab"].startswith("whsec_")
    assert secrets["Quiet"] == ""


BEFORE_TOKENS_ON_NEOZEN = "b2c6e81d4f39"


def test_api_tokens_move_to_neozen_and_back(engine: Engine) -> None:
    """Their hashes move, so the secrets their clients hold keep working."""
    config = alembic_config()
    command.upgrade(config, BEFORE_TOKENS_ON_NEOZEN)
    now = datetime.now(UTC)
    expiry = datetime(2027, 1, 1, tzinfo=UTC)
    with engine.begin() as db:
        for user_id, name, token_hash, writes in (
            (ANN, "ann", "a" * 64, True),
            (BOB, "bob", "b" * 64, False),
            (CY, "cy", None, False),
        ):
            insert(
                db, "subjects", id=f"s-{name}", email=f"{name}@example.com",
                is_active=True, is_verified=False, totp_enabled=False,
                created_at=now, updated_at=now,
            )  # fmt: skip
            insert(
                db, "user", id=user_id, subject_id=f"s-{name}", username=name,
                timezone="UTC", api_token_hash=token_hash,
                api_token_expires_at=expiry if token_hash else None,
                api_token_writes=writes, created_at=now, updated_at=now,
            )  # fmt: skip

    command.upgrade(config, "head")

    with engine.connect() as db:
        rows = db.execute(
            text("select subject_id, token_hash, scopes, revoked_at from api_tokens")
        )
        moved = {row.subject_id: row[1:] for row in rows}
    assert moved == {
        "s-ann": ("a" * 64, "project:read project:update", None),
        "s-bob": ("b" * 64, "project:read", None),
    }

    command.downgrade(config, BEFORE_TOKENS_ON_NEOZEN)

    with engine.connect() as db:
        rows = db.execute(
            text('select subject_id, api_token_hash, api_token_writes from "user"')
        )
        back = {row.subject_id: (row[1], bool(row[2])) for row in rows}
    assert back == {
        "s-ann": ("a" * 64, True),
        "s-bob": ("b" * 64, False),
        "s-cy": (None, False),
    }
