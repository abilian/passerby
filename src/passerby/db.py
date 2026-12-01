"""What the database code shares: the current time as stored, enums as
stored, the key-value store's table, the import of every area's models,
and whether the schema is at the latest migration, ours and NeoZen's."""

from __future__ import annotations

import importlib
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

from advanced_alchemy.base import UUIDAuditBase
from sqlalchemy import Enum, LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column

if TYPE_CHECKING:
    import enum

    from alembic.config import Config
    from sqlalchemy.engine import Connection

# Inside the package, so that an installed app can migrate its database.
MIGRATIONS = Path(__file__).parent / "migrations"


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
    "passerby.accounts.models",
    "passerby.projects.models",
    "passerby.sharing.models",
    "passerby.filtering.models",
    "passerby.tracking.models",
    "passerby.liveness.models",
    "passerby.reporting.models",
    "passerby.alerts.models",
)


def load_models() -> None:
    """Import every area's models."""
    for module in MODEL_MODULES:
        importlib.import_module(module)


# A store's namespace and a client's address, with Litestar's prefix.
MAX_STORE_KEY = 255


class StoreEntry(UUIDAuditBase):
    """A value of the app's key-value store (`passerby.web.stores`): the
    rate limits' counts, which every worker must see. Expired entries are
    deleted by the daily purge."""

    key: Mapped[str] = mapped_column(String(MAX_STORE_KEY), unique=True)
    value: Mapped[bytes] = mapped_column(LargeBinary)
    expires_at: Mapped[datetime | None] = mapped_column(default=None, index=True)


# Alembic is imported where it's used, not when the app starts: on import, it
# logs a line per plugin, which would open every process's log.


def alembic_config() -> Config:
    """The app's Alembic configuration, from a checkout or an installed
    package. alembic.ini, in a checkout, adds what writing a revision needs."""
    from alembic.config import Config  # noqa: PLC0415 - see above

    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    config.set_main_option("path_separator", "os")
    return config


@cache
def migration_heads() -> frozenset[str]:
    """The latest migrations, as the migration files name them: read once,
    as the files don't change while the app runs (/health asks often)."""
    from alembic.script import ScriptDirectory  # noqa: PLC0415 - above

    return frozenset(ScriptDirectory.from_config(alembic_config()).get_heads())


def schema_is_current(connection: Connection) -> bool:
    """True when the database has every migration applied (and no other):
    ours, and NeoZen's, which our Alembic environment runs first."""
    from alembic.runtime.migration import MigrationContext  # noqa: PLC0415 - above
    from neozen.storage.sqlalchemy.schema import (  # noqa: PLC0415 - above
        SCHEMA_REVISION,
        current_revision,
    )

    applied = set(MigrationContext.configure(connection).get_current_heads())
    return (
        applied == migration_heads() and current_revision(connection) == SCHEMA_REVISION
    )
