"""administrators are staff too: a check constraint

Revision ID: 8d3f5a1e6c27
Revises: 4e7a1c2b9d30
Create Date: 2026-11-12 22:00:00.000000
"""

from __future__ import annotations

from alembic import op

revision = "8d3f5a1e6c27"
down_revision = "4e7a1c2b9d30"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute('UPDATE "user" SET is_staff = true WHERE is_superuser')
    with op.batch_alter_table("user") as batch_op:
        batch_op.create_check_constraint(
            op.f("ck_user_superusers_are_staff"), "is_staff OR NOT is_superuser"
        )


def downgrade() -> None:
    with op.batch_alter_table("user") as batch_op:
        batch_op.drop_constraint(op.f("ck_user_superusers_are_staff"), type_="check")
