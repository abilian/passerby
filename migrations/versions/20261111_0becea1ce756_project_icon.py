"""project icon

Revision ID: 0becea1ce756
Revises: eeb3643f2c09
Create Date: 2026-11-11 23:44:19.271287
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import Text  # noqa: F401 - used by rendered JSONB types

revision = "0becea1ce756"
down_revision = "eeb3643f2c09"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("project", schema=None) as batch_op:
        batch_op.add_column(sa.Column("icon", sa.LargeBinary(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "icon_type", sa.String(length=32), server_default="", nullable=False
            )
        )
        batch_op.add_column(
            sa.Column(
                "icon_version", sa.String(length=16), server_default="", nullable=False
            )
        )
        batch_op.add_column(
            sa.Column("icon_uploaded", sa.Boolean(), server_default="0", nullable=False)
        )



def downgrade() -> None:
    with op.batch_alter_table("project", schema=None) as batch_op:
        batch_op.drop_column("icon_uploaded")
        batch_op.drop_column("icon_version")
        batch_op.drop_column("icon_type")
        batch_op.drop_column("icon")
