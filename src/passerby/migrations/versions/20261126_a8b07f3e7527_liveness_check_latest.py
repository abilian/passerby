"""index liveness checks by site and time: a site's latest check, without
reading all its checks for each of them

Revision ID: a8b07f3e7527
Revises: c41d8f0a6b27
Create Date: 2026-11-26 13:00:00
"""

from __future__ import annotations

from alembic import op

revision = "a8b07f3e7527"
down_revision = "c41d8f0a6b27"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_liveness_check_site_checked", "liveness_check", ["site_id", "checked_at"]
    )
    # The new index starts with site_id: it does this one's work.
    op.drop_index("ix_liveness_check_site_id", table_name="liveness_check")


def downgrade() -> None:
    op.create_index("ix_liveness_check_site_id", "liveness_check", ["site_id"])
    op.drop_index("ix_liveness_check_site_checked", table_name="liveness_check")
