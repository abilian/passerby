"""event excluded flag

Revision ID: 23c2f6f76d71
Revises: ee008225e276
Create Date: 2026-11-11 17:48:17.858067
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import Text  # noqa: F401 - used by rendered JSONB types

revision = "23c2f6f76d71"
down_revision = "ee008225e276"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("event", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("excluded", sa.Boolean(), server_default="0", nullable=False)
        )

    # Flag the events of visits already excluded.
    event = sa.table("event", sa.column("visit_id"), sa.column("excluded", sa.Boolean))
    visit = sa.table("visit", sa.column("id"), sa.column("excluded_reason"))
    excluded_visits = sa.select(visit.c.id).where(visit.c.excluded_reason.is_not(None))
    op.execute(
        event.update()
        .where(event.c.visit_id.in_(excluded_visits))
        .values(excluded=True)
    )

    with op.batch_alter_table("visit", schema=None) as batch_op:
        batch_op.create_index(
            "ix_visit_project_last_seen", ["project_id", "last_seen_at"], unique=False
        )



def downgrade() -> None:
    with op.batch_alter_table("visit", schema=None) as batch_op:
        batch_op.drop_index("ix_visit_project_last_seen")

    with op.batch_alter_table("event", schema=None) as batch_op:
        batch_op.drop_column("excluded")
