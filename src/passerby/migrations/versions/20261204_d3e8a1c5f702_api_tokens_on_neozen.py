"""API tokens on NeoZen

Revision ID: d3e8a1c5f702
Revises: b2c6e81d4f39
Create Date: 2026-12-04 12:00:00

Each account's token moves to NeoZen's `api_tokens`, which NeoZen's own
migrations, run before ours, make. Both keep the SHA-256 of the secret, so
a token keeps working: its secret is the same. A token that writes gets the
scope that lets it (`project:update`).
"""

from __future__ import annotations

from datetime import UTC, datetime

import sqlalchemy as sa
from advanced_alchemy.types import DateTimeUTC
from alembic import op
from neozen.core.utils import generate_id

revision = "d3e8a1c5f702"
down_revision = "b2c6e81d4f39"
branch_labels = None
depends_on = None

READS, WRITES = "project:read", "project:read project:update"
NAME = "API"

USERS = sa.table(
    "user",
    sa.column("subject_id", sa.String(64)),
    sa.column("api_token_hash", sa.String(64)),
    sa.column("api_token_expires_at", DateTimeUTC(timezone=True)),
    sa.column("api_token_writes", sa.Boolean()),
)
TOKENS = sa.table(
    "api_tokens",
    sa.column("id", sa.String(64)),
    sa.column("subject_id", sa.String(64)),
    sa.column("name", sa.String(128)),
    sa.column("token_hash", sa.String(64)),
    sa.column("hint", sa.String(64)),
    sa.column("scopes", sa.Text()),
    sa.column("created_at", DateTimeUTC(timezone=True)),
    sa.column("expires_at", DateTimeUTC(timezone=True)),
    sa.column("revoked_at", DateTimeUTC(timezone=True)),
)


def upgrade() -> None:
    db = op.get_bind()
    now = datetime.now(UTC)
    rows = db.execute(
        sa.select(
            USERS.c.subject_id,
            USERS.c.api_token_hash,
            USERS.c.api_token_expires_at,
            USERS.c.api_token_writes,
        ).where(USERS.c.api_token_hash.is_not(None))
    ).all()
    for subject_id, token_hash, expires_at, writes in rows:
        db.execute(
            TOKENS.insert().values(
                id=generate_id(),
                subject_id=subject_id,
                name=NAME,
                token_hash=token_hash,
                hint="",  # the secret isn't known: only its hash
                scopes=WRITES if writes else READS,
                created_at=now,
                expires_at=expires_at,
            )
        )
    with op.batch_alter_table("user", schema=None) as batch_op:
        batch_op.drop_column("api_token_writes")
        batch_op.drop_column("api_token_expires_at")
        batch_op.drop_column("api_token_hash")


def downgrade() -> None:
    """Each account gets back its latest token that isn't revoked."""
    with op.batch_alter_table("user", schema=None) as batch_op:
        batch_op.add_column(sa.Column("api_token_hash", sa.String(64), nullable=True))
        batch_op.add_column(
            sa.Column("api_token_expires_at", DateTimeUTC(timezone=True), nullable=True)
        )
        batch_op.add_column(
            sa.Column(
                "api_token_writes",
                sa.Boolean(),
                server_default=sa.false(),
                nullable=False,
            )
        )
    db = op.get_bind()
    rows = db.execute(
        sa.select(
            TOKENS.c.subject_id,
            TOKENS.c.token_hash,
            TOKENS.c.expires_at,
            TOKENS.c.scopes,
        )
        .where(TOKENS.c.revoked_at.is_(None))
        .order_by(TOKENS.c.created_at)
    ).all()
    for subject_id, token_hash, expires_at, scopes in rows:  # the latest last
        db.execute(
            USERS.update()
            .where(USERS.c.subject_id == subject_id)
            .values(
                api_token_hash=token_hash,
                api_token_expires_at=expires_at,
                api_token_writes="project:update" in scopes.split(),
            )
        )
