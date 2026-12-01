"""hosting networks

Revision ID: 1a1ae69ded81
Revises: 78725731e933
Create Date: 2026-11-12 07:25:27.907069
"""

from __future__ import annotations

import advanced_alchemy.types
import sqlalchemy as sa
from alembic import op
from sqlalchemy import Text  # noqa: F401 - used by rendered JSONB types

revision = "1a1ae69ded81"
down_revision = "78725731e933"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "hosting_network",
        sa.Column("id", advanced_alchemy.types.guid.GUID(length=16), nullable=False),
        sa.Column("asn", sa.Integer(), nullable=False),
        sa.Column("org", sa.String(), nullable=False),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_hosting_network")),
        sa.UniqueConstraint("asn", name=op.f("uq_hosting_network_asn")),
    )
    with op.batch_alter_table("project", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("excluded_asns", sa.String(), server_default="", nullable=False)
        )


def downgrade() -> None:
    with op.batch_alter_table("project", schema=None) as batch_op:
        batch_op.drop_column("excluded_asns")

    op.drop_table("hosting_network")
