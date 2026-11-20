"""index excluded visits: their oldest, for the purge and the health page,
without reading every visit

Revision ID: 5c1e0a7d9b42
Revises: 2d363b6d81df
Create Date: 2026-11-20 09:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "5c1e0a7d9b42"
down_revision = "2d363b6d81df"
branch_labels = None
depends_on = None

EXCLUDED = sa.text("excluded_reason IS NOT NULL")


def upgrade() -> None:
    op.create_index(
        "ix_visit_excluded_started",
        "visit",
        ["started_at"],
        postgresql_where=EXCLUDED,
        sqlite_where=EXCLUDED,
    )


def downgrade() -> None:
    op.drop_index("ix_visit_excluded_started", table_name="visit")
