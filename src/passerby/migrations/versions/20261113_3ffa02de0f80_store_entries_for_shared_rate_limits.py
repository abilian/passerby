"""store entries: the rate limits' counts, shared by every worker

Revision ID: 3ffa02de0f80
Revises: b7e2c4d91a05
Create Date: 2026-11-13 08:20:24.585319
"""

from __future__ import annotations

import advanced_alchemy.types
import sqlalchemy as sa
from alembic import op
from sqlalchemy import Text  # noqa: F401 - used by rendered JSONB types

revision = "3ffa02de0f80"
down_revision = "b7e2c4d91a05"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "store_entry",
        sa.Column("id", advanced_alchemy.types.guid.GUID(length=16), nullable=False),
        sa.Column("key", sa.String(length=255), nullable=False),
        sa.Column("value", sa.LargeBinary(), nullable=False),
        sa.Column(
            "expires_at",
            advanced_alchemy.types.datetime.DateTimeUTC(timezone=True),
            nullable=True,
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_store_entry")),
        sa.UniqueConstraint("key", name=op.f("uq_store_entry_key")),
    )
    with op.batch_alter_table("store_entry", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_store_entry_expires_at"), ["expires_at"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("store_entry", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_store_entry_expires_at"))

    op.drop_table("store_entry")
