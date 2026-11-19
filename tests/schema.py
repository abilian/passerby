"""The tests' tables, made from the models at once: a deployed database is
migrated instead (`abilian-analytics db upgrade`)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from advanced_alchemy.base import UUIDAuditBase
from neozen.storage.sqlalchemy.base import Base as NeoZenBase
from neozen.storage.sqlalchemy.models import Role as RoleRow

from app.accounts.models import ROLE_ROWS
from app.db import load_models

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection


def create_tables(connection: Connection) -> None:
    """Every table, NeoZen's first, since ours point at its subjects; and
    the roles' rows, which the migrations add."""
    load_models()
    NeoZenBase.metadata.create_all(connection)
    UUIDAuditBase.metadata.create_all(connection)
    connection.execute(
        RoleRow.__table__.insert(),
        [{**row, "is_system": True} for row in ROLE_ROWS.values()],
    )


def drop_tables(connection: Connection) -> None:
    """Every table, ours first."""
    load_models()
    UUIDAuditBase.metadata.drop_all(connection)
    NeoZenBase.metadata.drop_all(connection)
