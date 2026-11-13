"""entry and exit pages on visits, filled from their page views

Revision ID: 882422b477b9
Revises: 3ffa02de0f80
Create Date: 2026-11-14 00:12:20.126743
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "882422b477b9"
down_revision = "3ffa02de0f80"
branch_labels = None
depends_on = None

visit = sa.table(
    "visit",
    sa.column("id"),
    sa.column("entry_path", sa.String),
    sa.column("entry_query", sa.String),
    sa.column("exit_path", sa.String),
)
event = sa.table(
    "event",
    sa.column("id"),
    sa.column("visit_id"),
    sa.column("type", sa.String),
    sa.column("occurred_at"),
    sa.column("path", sa.String),
    sa.column("query", sa.String),
)


def page_view(column: Any, *order: Any) -> Any:
    """The column of the visit's first page view in this order."""
    return (
        sa.select(column)
        .where(event.c.visit_id == visit.c.id, event.c.type == "pageview")
        .order_by(*order)
        .limit(1)
        .scalar_subquery()
    )


def upgrade() -> None:
    with op.batch_alter_table("visit", schema=None) as batch_op:
        batch_op.add_column(sa.Column("entry_path", sa.String(), nullable=True))
        batch_op.add_column(
            sa.Column("entry_query", sa.String(), server_default="", nullable=False)
        )
        batch_op.add_column(sa.Column("exit_path", sa.String(), nullable=True))

    # Each visit's page views, through the (visit_id, client_id) index.
    first = (event.c.occurred_at, event.c.id)
    last = (event.c.occurred_at.desc(), event.c.id.desc())
    op.get_bind().execute(
        visit.update().values(
            entry_path=page_view(event.c.path, *first),
            entry_query=sa.func.coalesce(page_view(event.c.query, *first), ""),
            exit_path=page_view(event.c.path, *last),
        )
    )


def downgrade() -> None:
    with op.batch_alter_table("visit", schema=None) as batch_op:
        batch_op.drop_column("exit_path")
        batch_op.drop_column("entry_query")
        batch_op.drop_column("entry_path")
