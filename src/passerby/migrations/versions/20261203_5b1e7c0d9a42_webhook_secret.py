"""a secret per webhook, that signs its posts; the webhooks already set get
one

Revision ID: 5b1e7c0d9a42
Revises: 3f6a2d8c1b94
Create Date: 2026-12-03 10:00:00
"""

from __future__ import annotations

import base64
import secrets

import sqlalchemy as sa
from alembic import op

revision = "5b1e7c0d9a42"
down_revision = "3f6a2d8c1b94"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("project", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "webhook_secret",
                sa.String(length=64),
                server_default="",
                nullable=False,
            )
        )
    # The ids go back as they came: the GUID type stores them differently on
    # SQLite and PostgreSQL.
    conn = op.get_bind()
    hooked = conn.execute(sa.text("SELECT id FROM project WHERE webhook_url != ''"))
    for (project_id,) in hooked.all():
        # As passerby.alerts.send.webhook_secret makes them: a migration
        # doesn't import the app, which changes after it.
        secret = "whsec_" + base64.b64encode(secrets.token_bytes(24)).decode()
        conn.execute(
            sa.text("UPDATE project SET webhook_secret = :secret WHERE id = :id"),
            {"secret": secret, "id": project_id},
        )


def downgrade() -> None:
    with op.batch_alter_table("project", schema=None) as batch_op:
        batch_op.drop_column("webhook_secret")
