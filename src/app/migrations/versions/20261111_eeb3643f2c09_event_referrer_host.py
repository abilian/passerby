"""event referrer host

Revision ID: eeb3643f2c09
Revises: 23c2f6f76d71
Create Date: 2026-11-11 18:50:17.682290
"""

from __future__ import annotations

from urllib.parse import urlsplit

import sqlalchemy as sa
from alembic import op
from sqlalchemy import Text  # noqa: F401 - used by rendered JSONB types

revision = "eeb3643f2c09"
down_revision = "23c2f6f76d71"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("event", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "referrer_host",
                sa.String(length=255),
                server_default="",
                nullable=False,
            )
        )

    # Fill it in from the stored referrer URLs.
    event = sa.table(
        "event",
        sa.column("id"),
        sa.column("referrer", sa.String),
        sa.column("referrer_host", sa.String),
    )
    connection = op.get_bind()
    rows = connection.execute(
        sa.select(event.c.id, event.c.referrer).where(event.c.referrer != "")
    ).all()
    updates = [
        {"event_id": event_id, "host": _hostname(referrer)}
        for event_id, referrer in rows
    ]
    statement = (
        event.update()
        .where(event.c.id == sa.bindparam("event_id"))
        .values(referrer_host=sa.bindparam("host"))
    )
    for start in range(0, len(updates), 5000):
        connection.execute(statement, updates[start : start + 5000])


def _hostname(url: str) -> str:
    """The app's normalize_hostname as of this migration, frozen here."""
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    return host.removeprefix("www.")


def downgrade() -> None:
    with op.batch_alter_table("event", schema=None) as batch_op:
        batch_op.drop_column("referrer_host")
