"""What the database code shares: the current time as stored, enums as
stored, the key-value store's table, the import of every area's models,
the tables made at once (for the tests) and whether the schema is at the
latest migration, ours and NeoZen's."""

from __future__ import annotations

import importlib
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

from advanced_alchemy.base import UUIDAuditBase
from neozen.storage.sqlalchemy.base import Base as NeoZenBase
from sqlalchemy import Enum, LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column

if TYPE_CHECKING:
    import enum

    from alembic.config import Config
    from sqlalchemy.engine import Connection

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def utcnow() -> datetime:
    """Get the current UTC time."""
    return datetime.now(UTC)


def string_enum(enum_class: type[enum.Enum], length: int = 16) -> Enum:
    """Store an enum by value in a plain string column.

    No native database type: those outlive their tables on PostgreSQL
    and complicate migrations.
    """
    return Enum(
        enum_class,
        values_callable=lambda members: [m.value for m in members],
        native_enum=False,
        length=length,
    )


# Every area's models: the metadata needs all the tables (Alembic, the
# tests), and the mappers resolve relationships named as strings once all
# the classes are loaded.
MODEL_MODULES = (
    "app.accounts.models",
    "app.projects.models",
    "app.sharing.models",
    "app.filtering.models",
    "app.tracking.models",
    "app.liveness.models",
    "app.reporting.models",
    "app.alerts.models",
)


def load_models() -> None:
    """Import every area's models."""
    for module in MODEL_MODULES:
        importlib.import_module(module)


def create_tables(connection: Connection) -> None:
    """Every table, as the models define them: NeoZen's first, since ours
    point at its subjects. A deployed database is migrated instead."""
    load_models()
    NeoZenBase.metadata.create_all(connection)
    UUIDAuditBase.metadata.create_all(connection)


def drop_tables(connection: Connection) -> None:
    """Every table, ours first."""
    load_models()
    UUIDAuditBase.metadata.drop_all(connection)
    NeoZenBase.metadata.drop_all(connection)


# A store's namespace and a client's address, with Litestar's prefix.
MAX_STORE_KEY = 255


class StoreEntry(UUIDAuditBase):
    """A value of the app's key-value store (`app.web.stores`): the
    rate limits' counts, which every worker must see. Expired entries are
    deleted by the daily purge."""

    key: Mapped[str] = mapped_column(String(MAX_STORE_KEY), unique=True)
    value: Mapped[bytes] = mapped_column(LargeBinary)
    expires_at: Mapped[datetime | None] = mapped_column(default=None, index=True)


# Alembic is imported where it's used, not when the app starts: on import, it
# logs a line per plugin, which would open every process's log.


def alembic_config() -> Config:
    """The project's Alembic configuration, wherever we're run from."""
    from alembic.config import Config  # noqa: PLC0415 - see above

    return Config(PROJECT_ROOT / "alembic.ini")


@cache
def migration_heads() -> frozenset[str]:
    """The latest migrations, as the migration files name them: read once,
    as the files don't change while the app runs (/health asks often)."""
    from alembic.script import ScriptDirectory  # noqa: PLC0415 - above

    return frozenset(ScriptDirectory.from_config(alembic_config()).get_heads())


def schema_is_current(connection: Connection) -> bool:
    """True when the database has every migration applied (and no other):
    ours, and NeoZen's, which `upgrade_schemas` runs first."""
    from alembic.runtime.migration import MigrationContext  # noqa: PLC0415 - above
    from neozen.storage.sqlalchemy.schema import (  # noqa: PLC0415 - above
        SCHEMA_REVISION,
        current_revision,
    )

    applied = set(MigrationContext.configure(connection).get_current_heads())
    return (
        applied == migration_heads() and current_revision(connection) == SCHEMA_REVISION
    )


def upgrade_schemas(url: str) -> None:
    """Run every migration: NeoZen's, then ours, whose tables point at
    NeoZen's (the deploy's first step, `abilian-analytics db upgrade`)."""
    from alembic import command  # noqa: PLC0415 - above
    from neozen.storage.sqlalchemy.schema import upgrade_schema  # noqa: PLC0415

    upgrade_schema(url)
    command.upgrade(alembic_config(), "head")
