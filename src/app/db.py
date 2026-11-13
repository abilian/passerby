"""What the database code shares: the current time as stored, enums as
stored, and whether the schema is at the latest migration."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Enum

if TYPE_CHECKING:
    import enum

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


def alembic_config() -> Config:
    """The project's Alembic configuration, wherever we're run from."""
    return Config(PROJECT_ROOT / "alembic.ini")


def schema_is_current(connection: Connection) -> bool:
    """True when the database has every migration applied (and no other)."""
    heads = set(ScriptDirectory.from_config(alembic_config()).get_heads())
    applied = set(MigrationContext.configure(connection).get_current_heads())
    return applied == heads
