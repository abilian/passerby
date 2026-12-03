"""email reports to addresses without an account

Revision ID: 8d24f6a1c0e3
Revises: 5b1e7c0d9a42
Create Date: 2026-12-03 11:00:00
"""

from __future__ import annotations

import advanced_alchemy
import sqlalchemy as sa
from alembic import op

revision = "8d24f6a1c0e3"
down_revision = "5b1e7c0d9a42"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "report_recipient",
        sa.Column(
            "project_id", advanced_alchemy.types.guid.GUID(length=16), nullable=False
        ),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column(
            "frequency",
            sa.Enum(
                "weekly", "monthly", name="frequency", native_enum=False, length=16
            ),
            nullable=False,
        ),
        sa.Column("last_sent_on", sa.Date(), nullable=False),
        sa.Column("token", sa.String(length=64), nullable=False),
        sa.Column("id", advanced_alchemy.types.guid.GUID(length=16), nullable=False),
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
            name=op.f("fk_report_recipient_project_id_project"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_report_recipient")),
        sa.UniqueConstraint(
            "project_id", "email", name=op.f("uq_report_recipient_project_id")
        ),
        sa.UniqueConstraint("token", name=op.f("uq_report_recipient_token")),
    )
    with op.batch_alter_table("report_recipient", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_report_recipient_project_id"), ["project_id"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("report_recipient", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_report_recipient_project_id"))
    op.drop_table("report_recipient")
