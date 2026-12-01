"""roles on neozen: staff and administrators become NeoZen role
assignments (the roles `staff` and `superuser`), in place of two flags

Revision ID: 2d363b6d81df
Revises: ae826b8acf38
Create Date: 2026-11-18 09:56:22.667017
"""

from __future__ import annotations

from datetime import UTC, datetime

import sqlalchemy as sa
from advanced_alchemy.types import DateTimeUTC
from alembic import op
from neozen.core.authz.models import ScopeType
from neozen.core.crypto import generate_token

revision = "2d363b6d81df"
down_revision = "ae826b8acf38"
branch_labels = None
depends_on = None

# The tables as this migration sees them, whatever the models become.
USERS = sa.table(
    "user",
    sa.column("subject_id", sa.String(64)),
    sa.column("is_staff", sa.Boolean()),
    sa.column("is_superuser", sa.Boolean()),
)
ROLES = sa.table(
    "roles",
    sa.column("id", sa.String(64)),
    sa.column("name", sa.String(64)),
    sa.column("description", sa.Text()),
    sa.column("permissions", sa.Text()),
    sa.column("is_system", sa.Boolean()),
    sa.column("created_at", DateTimeUTC(timezone=True)),
    sa.column("updated_at", DateTimeUTC(timezone=True)),
)
ASSIGNMENTS = sa.table(
    "role_assignments",
    sa.column("id", sa.String(64)),
    sa.column("subject_id", sa.String(64)),
    sa.column("role_id", sa.String(64)),
    sa.column("scope_type", sa.Enum(ScopeType)),
    sa.column("granted_at", sa.DateTime(timezone=True)),
)
# As passerby.accounts.models.ROLE_ROWS has them; the superuser is NeoZen's
# built-in role, which NeoZen's console may have added already.
SUPERUSER = "builtin:superuser"
STAFF = "analytics:staff"
ROLE_ROWS = [
    {
        "id": SUPERUSER,
        "name": "superuser",
        "description": "Full system access",
        "permissions": "*:*",
    },
    {
        "id": STAFF,
        "name": "staff",
        "description": "Sees how the instance runs",
        "permissions": "instance:read",
    },
]


def upgrade() -> None:
    db = op.get_bind()
    now = datetime.now(UTC)
    existing = set(db.scalars(sa.select(ROLES.c.id)))
    for row in ROLE_ROWS:
        if row["id"] not in existing:
            db.execute(
                ROLES.insert().values(
                    **row, is_system=True, created_at=now, updated_at=now
                )
            )

    # An administrator gets `superuser` (which counts as staff), staff alone
    # gets `staff`.
    for user in db.execute(
        sa.select(USERS.c.subject_id, USERS.c.is_staff, USERS.c.is_superuser)
    ):
        role = SUPERUSER if user.is_superuser else STAFF if user.is_staff else None
        if role is not None:
            db.execute(
                ASSIGNMENTS.insert().values(
                    id=generate_token(prefix="role_"),
                    subject_id=user.subject_id,
                    role_id=role,
                    scope_type=ScopeType.GLOBAL,
                    granted_at=now,
                )
            )

    with op.batch_alter_table("user") as batch_op:
        batch_op.drop_constraint(
            batch_op.f("ck_user_superusers_are_staff"), type_="check"
        )
        batch_op.drop_column("is_staff")
        batch_op.drop_column("is_superuser")


def downgrade() -> None:
    with op.batch_alter_table("user") as batch_op:
        batch_op.add_column(
            sa.Column("is_staff", sa.Boolean(), nullable=False, server_default="0")
        )
        batch_op.add_column(
            sa.Column("is_superuser", sa.Boolean(), nullable=False, server_default="0")
        )

    db = op.get_bind()
    granted = sa.select(ASSIGNMENTS.c.subject_id).where(
        ASSIGNMENTS.c.scope_type == ScopeType.GLOBAL
    )
    db.execute(
        USERS.update()
        .where(USERS.c.subject_id.in_(granted.where(ASSIGNMENTS.c.role_id == STAFF)))
        .values(is_staff=True)
    )
    db.execute(
        USERS.update()
        .where(
            USERS.c.subject_id.in_(granted.where(ASSIGNMENTS.c.role_id == SUPERUSER))
        )
        .values(is_staff=True, is_superuser=True)
    )
    # The flags hold them again; the built-in superuser role stays NeoZen's.
    db.execute(
        ASSIGNMENTS.delete().where(
            ASSIGNMENTS.c.role_id.in_([STAFF, SUPERUSER]),
            ASSIGNMENTS.c.scope_type == ScopeType.GLOBAL,
            ASSIGNMENTS.c.subject_id.in_(sa.select(USERS.c.subject_id)),
        )
    )
    db.execute(ROLES.delete().where(ROLES.c.id == STAFF))

    with op.batch_alter_table("user") as batch_op:
        batch_op.create_check_constraint(
            "superusers_are_staff", "is_staff OR NOT is_superuser"
        )
