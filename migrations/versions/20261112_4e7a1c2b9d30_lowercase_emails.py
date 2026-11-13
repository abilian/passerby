"""emails in lower case, as they are now stored and looked up

Revision ID: 4e7a1c2b9d30
Revises: 6b2898bf913b
Create Date: 2026-11-12 19:00:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "4e7a1c2b9d30"
down_revision = "6b2898bf913b"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Two accounts whose emails differ only by case would break the unique
    # constraint halfway: say which, so someone merges or renames them.
    clashes = (
        op.get_bind()
        .execute(
            sa.text(
                'SELECT lower(trim(email)) FROM "user" '
                "GROUP BY lower(trim(email)) HAVING count(*) > 1"
            )
        )
        .scalars()
        .all()
    )
    if clashes:
        msg = (
            "Accounts whose emails differ only by case: "
            f"{', '.join(clashes)}. Merge or rename them, then upgrade again."
        )
        raise RuntimeError(msg)
    op.execute('UPDATE "user" SET email = lower(trim(email))')


def downgrade() -> None:
    """The original case isn't kept: nothing to undo."""
