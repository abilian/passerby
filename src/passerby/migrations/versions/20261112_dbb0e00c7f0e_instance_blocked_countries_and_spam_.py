"""instance blocked countries and spam referrers

Revision ID: dbb0e00c7f0e
Revises: 0889b3c5c142
Create Date: 2026-11-12 12:33:54.858106
"""

from __future__ import annotations

import advanced_alchemy.types
import sqlalchemy as sa
from alembic import op
from sqlalchemy import Text  # noqa: F401 - used by rendered JSONB types

revision = "dbb0e00c7f0e"
down_revision = "0889b3c5c142"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "blocked_country",
        sa.Column("id", advanced_alchemy.types.guid.GUID(length=16), nullable=False),
        sa.Column("code", sa.String(length=2), nullable=False),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_blocked_country")),
        sa.UniqueConstraint("code", name=op.f("uq_blocked_country_code")),
    )
    op.create_table(
        "spam_referrer",
        sa.Column("id", advanced_alchemy.types.guid.GUID(length=16), nullable=False),
        sa.Column("domain", sa.String(length=255), nullable=False),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_spam_referrer")),
        sa.UniqueConstraint("domain", name=op.f("uq_spam_referrer_domain")),
    )


def downgrade() -> None:
    op.drop_table("spam_referrer")
    op.drop_table("blocked_country")
