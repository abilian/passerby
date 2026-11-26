"""project viewers

Revision ID: 1b5be2c5a6e0
Revises: 97bbd8425a29
Create Date: 2026-11-12 09:04:54.560678
"""

from __future__ import annotations

import advanced_alchemy.types
import sqlalchemy as sa
from alembic import op
from sqlalchemy import Text  # noqa: F401 - used by rendered JSONB types

revision = "1b5be2c5a6e0"
down_revision = "97bbd8425a29"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "project_viewer",
        sa.Column("id", advanced_alchemy.types.guid.GUID(length=16), nullable=False),
        sa.Column(
            "project_id", advanced_alchemy.types.guid.GUID(length=16), nullable=False
        ),
        sa.Column(
            "user_id", advanced_alchemy.types.guid.GUID(length=16), nullable=False
        ),
        sa.Column("sa_orm_sentinel", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            advanced_alchemy.types.datetime.DateTimeUTC(timezone=True),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            advanced_alchemy.types.datetime.DateTimeUTC(timezone=True),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["project.id"],
            name=op.f("fk_project_viewer_project_id_project"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["user.id"], name=op.f("fk_project_viewer_user_id_user")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_project_viewer")),
        sa.UniqueConstraint(
            "project_id", "user_id", name=op.f("uq_project_viewer_project_id")
        ),
    )
    with op.batch_alter_table("project_viewer", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_project_viewer_project_id"), ["project_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_project_viewer_user_id"), ["user_id"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("project_viewer", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_project_viewer_user_id"))
        batch_op.drop_index(batch_op.f("ix_project_viewer_project_id"))

    op.drop_table("project_viewer")
