"""Alembic environment: the app's models and its configured database."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from advanced_alchemy.base import UUIDAuditBase
from advanced_alchemy.types import GUID
from alembic import context
from neozen.storage.sqlalchemy.schema import (
    exclude_neozen_tables,
    run_neozen_migrations,
)
from sqlalchemy import pool
from sqlalchemy.ext.asyncio import create_async_engine

from passerby.config import get_settings
from passerby.db import load_models

if TYPE_CHECKING:
    from alembic.runtime.environment import NameFilterParentNames, NameFilterType
    from sqlalchemy.engine import Connection

load_models()  # registers every table
target_metadata = UUIDAuditBase.metadata


def compare_type(
    context: Any, inspected: Any, metadata: Any, inspected_type: Any, metadata_type: Any
) -> bool | None:
    """Default comparison, except for UUIDs: SQLite reflects GUID columns as
    NUMERIC, which would report a change on every run."""
    if isinstance(metadata_type, GUID):
        return False
    return None


def include_name(
    name: str | None, type_: NameFilterType, parent_names: NameFilterParentNames
) -> bool:
    """Leave Myxo's tables (myxo_*) to `myxo migrate`, and NeoZen's to its
    own migrations (`run_sync` runs them first): autogenerate would
    otherwise drop them."""
    if type_ == "table" and name is not None and name.startswith("myxo_"):
        return False
    # NeoZen's hook types the parent names' keys as plain strings.
    names = {str(key): value for key, value in parent_names.items()}
    return exclude_neozen_tables(name, type_, names)


def configure(**kwargs: Any) -> None:
    context.configure(
        target_metadata=target_metadata,
        compare_type=compare_type,
        include_name=include_name,
        # SQLite can't ALTER most things: rebuild tables instead.
        render_as_batch=True,
        **kwargs,
    )


def run_offline() -> None:
    configure(url=get_settings().async_database_url, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_sync(connection: Connection) -> None:
    """NeoZen's migrations, then ours, whose tables point at NeoZen's: one
    transaction where the database allows it. Offline (`--sql`), NeoZen's
    can't run: they need a connection."""
    configure(connection=connection)
    with context.begin_transaction():
        run_neozen_migrations(connection)
        context.run_migrations()


async def run_online() -> None:
    engine = create_async_engine(
        get_settings().async_database_url, poolclass=pool.NullPool
    )
    async with engine.connect() as connection:
        await connection.run_sync(run_sync)
    await engine.dispose()


if context.is_offline_mode():
    run_offline()
else:
    asyncio.run(run_online())
