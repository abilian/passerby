"""public pages and widgets of a project, and when its sites' domains expire

Revision ID: e4b9c2f17a60
Revises: c7a35e9b2d18
Create Date: 2026-12-03 13:00:00
"""

from __future__ import annotations

import advanced_alchemy
import sqlalchemy as sa
from alembic import op

revision = "e4b9c2f17a60"
down_revision = "c7a35e9b2d18"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("project", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "public_key", sa.String(length=32), server_default="", nullable=False
            )
        )
    with op.batch_alter_table("site", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "domain_expires_at",
                advanced_alchemy.types.datetime.DateTimeUTC(timezone=True),
                nullable=True,
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("site", schema=None) as batch_op:
        batch_op.drop_column("domain_expires_at")
    with op.batch_alter_table("project", schema=None) as batch_op:
        batch_op.drop_column("public_key")
