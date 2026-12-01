"""a site per project and hostname: a hostname whose pattern moves to
another project gets a site there, and its first site keeps its history

Revision ID: 3f6a2d8c1b94
Revises: a8b07f3e7527
Create Date: 2026-11-29 10:00:00
"""

from __future__ import annotations

from alembic import op

revision = "3f6a2d8c1b94"
down_revision = "a8b07f3e7527"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("site", schema=None) as batch_op:
        batch_op.drop_constraint(batch_op.f("uq_site_hostname"), type_="unique")
        batch_op.create_unique_constraint(
            batch_op.f("uq_site_project_id"), ["project_id", "hostname"]
        )


def downgrade() -> None:
    # Fails while a hostname has sites in two projects: merge them first.
    with op.batch_alter_table("site", schema=None) as batch_op:
        batch_op.drop_constraint(batch_op.f("uq_site_project_id"), type_="unique")
        batch_op.create_unique_constraint(batch_op.f("uq_site_hostname"), ["hostname"])
