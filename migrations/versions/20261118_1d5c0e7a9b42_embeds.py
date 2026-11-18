"""embeds: the sites a share link may be framed on

Revision ID: 1d5c0e7a9b42
Revises: 6e8ff6a86c82
Create Date: 2026-11-18 10:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "1d5c0e7a9b42"
down_revision = "6e8ff6a86c82"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("share_link") as batch:
        batch.add_column(
            sa.Column("embed_on", sa.String(), server_default="", nullable=False)
        )


def downgrade() -> None:
    with op.batch_alter_table("share_link") as batch:
        batch.drop_column("embed_on")
