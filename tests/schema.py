"""The tests' tables, made from the models at once: a deployed database is
migrated instead (`alembic upgrade head`)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from advanced_alchemy.base import UUIDAuditBase
from neozen.storage.sqlalchemy.base import Base as NeoZenBase
from neozen.storage.sqlalchemy.models import Role as RoleRow
from sqlalchemy import insert

from passerby.accounts.roles import ROLE_ROWS
from passerby.db import load_models

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection


def create_tables(connection: Connection) -> None:
    """Every table, NeoZen's first, since ours point at its subjects; and
    the roles' rows, which the migrations add."""
    load_models()
    NeoZenBase.metadata.create_all(connection)
    UUIDAuditBase.metadata.create_all(connection)
    connection.execute(insert(RoleRow), ROLE_ROWS)


def drop_tables(connection: Connection) -> None:
    """Every table, ours first."""
    load_models()
    UUIDAuditBase.metadata.drop_all(connection)
    NeoZenBase.metadata.drop_all(connection)
