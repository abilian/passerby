"""keep only pages' UTM parameters, and referrers without their query string

Revision ID: b7e2c4d91a05
Revises: 8d3f5a1e6c27
Create Date: 2026-11-13 10:00:00.000000
"""

from __future__ import annotations

from urllib.parse import parse_qsl, urlencode

import sqlalchemy as sa
from alembic import op

revision = "b7e2c4d91a05"
down_revision = "8d3f5a1e6c27"
branch_labels = None
depends_on = None

event = sa.table(
    "event",
    sa.column("id"),  # as stored: a UUID or 16 bytes, whatever the dialect
    sa.column("query", sa.String),
    sa.column("referrer", sa.String),
)


UTM_PARAMETERS = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content"}


def campaign_query(query: str) -> str:
    """As `app.models.visit.campaign_query` did when this was written."""
    pairs = parse_qsl(query, keep_blank_values=True)
    return urlencode([(key, value) for key, value in pairs if key in UTM_PARAMETERS])


def upgrade() -> None:
    db = op.get_bind()
    # Most query strings name no campaign: emptied in one statement.
    db.execute(
        event.update()
        .where(event.c.query != "", event.c.query.not_like("%utm%"))
        .values(query="")
    )
    rows = db.execute(
        sa.select(event.c.id, event.c.query).where(event.c.query.like("%utm%"))
    ).all()
    changed = [
        {"row_id": row_id, "kept": kept}
        for row_id, query in rows
        if (kept := campaign_query(query)) != query
    ]
    if changed:
        db.execute(
            event.update()
            .where(event.c.id == sa.bindparam("row_id"))
            .values(query=sa.bindparam("kept")),
            changed,
        )
    before_query = (
        sa.func.split_part(event.c.referrer, "?", 1)
        if db.dialect.name == "postgresql"
        else sa.func.substr(
            event.c.referrer, 1, sa.func.instr(event.c.referrer, "?") - 1
        )
    )
    db.execute(
        event.update().where(event.c.referrer.like("%?%")).values(referrer=before_query)
    )


def downgrade() -> None:
    """Nothing to do: what was stripped is gone."""
