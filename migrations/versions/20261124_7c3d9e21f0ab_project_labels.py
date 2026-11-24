"""project labels

Revision ID: 7c3d9e21f0ab
Revises: 5c1e0a7d9b42
Create Date: 2026-11-24 09:00:00
"""

from __future__ import annotations

import advanced_alchemy.types
import sqlalchemy as sa
from alembic import op

revision = "7c3d9e21f0ab"
down_revision = "5c1e0a7d9b42"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "project_label",
        sa.Column("id", advanced_alchemy.types.guid.GUID(length=16), nullable=False),
        sa.Column(
            "project_id", advanced_alchemy.types.guid.GUID(length=16), nullable=False
        ),
        sa.Column("name", sa.String(length=50), nullable=False),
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
            name=op.f("fk_project_label_project_id_project"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_project_label")),
        sa.UniqueConstraint(
            "project_id", "name", name=op.f("uq_project_label_project_id")
        ),
    )
    with op.batch_alter_table("project_label", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_project_label_project_id"), ["project_id"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("project_label", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_project_label_project_id"))

    op.drop_table("project_label")
