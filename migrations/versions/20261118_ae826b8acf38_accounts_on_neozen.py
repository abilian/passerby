"""accounts on neozen: each user's email, password hash and active flag
move to NeoZen's subjects, which `abilian-analytics db upgrade` creates
first; sessions move there too, so the old cookies sign nobody in

Revision ID: ae826b8acf38
Revises: 1d5c0e7a9b42
Create Date: 2026-11-18 08:41:21.218850
"""

from __future__ import annotations

import sqlalchemy as sa
from advanced_alchemy.types import GUID, DateTimeUTC
from alembic import op

revision = "ae826b8acf38"
down_revision = "1d5c0e7a9b42"
branch_labels = None
depends_on = None

# The tables as this migration sees them, whatever the models become.
USERS = sa.table(
    "user",
    sa.column("id", GUID(length=16)),
    sa.column("subject_id", sa.String(64)),
    sa.column("email", sa.String(254)),
    sa.column("password_hash", sa.String(256)),
    sa.column("is_active", sa.Boolean()),
    sa.column("created_at", DateTimeUTC(timezone=True)),
    sa.column("updated_at", DateTimeUTC(timezone=True)),
)
SUBJECTS = sa.table(
    "subjects",
    sa.column("id", sa.String(64)),
    sa.column("email", sa.String(255)),
    sa.column("hashed_password", sa.Text()),
    sa.column("is_active", sa.Boolean()),
    sa.column("is_verified", sa.Boolean()),
    sa.column("totp_enabled", sa.Boolean()),
    sa.column("created_at", DateTimeUTC(timezone=True)),
    sa.column("updated_at", DateTimeUTC(timezone=True)),
)


def upgrade() -> None:
    with op.batch_alter_table("user") as batch_op:
        batch_op.add_column(sa.Column("subject_id", sa.String(64), nullable=True))

    # One subject per user, with the user's id as its own (as `User.new`
    # does): the password hashes are Argon2id, which NeoZen reads as they
    # are; the few PBKDF2 ones left an administrator resets.
    db = op.get_bind()
    for user in db.execute(
        sa.select(
            USERS.c.id,
            USERS.c.email,
            USERS.c.password_hash,
            USERS.c.is_active,
            USERS.c.created_at,
            USERS.c.updated_at,
        )
    ):
        subject_id = str(user.id)
        db.execute(
            SUBJECTS.insert().values(
                id=subject_id,
                email=user.email.lower(),
                hashed_password=user.password_hash,
                is_active=user.is_active,
                is_verified=False,
                totp_enabled=False,
                created_at=user.created_at,
                updated_at=user.updated_at,
            )
        )
        db.execute(
            USERS.update().where(USERS.c.id == user.id).values(subject_id=subject_id)
        )

    with op.batch_alter_table("user") as batch_op:
        batch_op.alter_column("subject_id", existing_type=sa.String(64), nullable=False)
        batch_op.drop_constraint(batch_op.f("uq_user_email"), type_="unique")
        batch_op.create_unique_constraint(
            batch_op.f("uq_user_subject_id"), ["subject_id"]
        )
        batch_op.create_foreign_key(
            batch_op.f("fk_user_subject_id_subjects"),
            "subjects",
            ["subject_id"],
            ["id"],
            ondelete="CASCADE",
        )
        batch_op.drop_column("email")
        batch_op.drop_column("sessions_valid_after")
        batch_op.drop_column("password_hash")
        batch_op.drop_column("is_active")


def downgrade() -> None:
    with op.batch_alter_table("user") as batch_op:
        batch_op.add_column(sa.Column("is_active", sa.Boolean(), nullable=True))
        batch_op.add_column(sa.Column("password_hash", sa.String(256), nullable=True))
        batch_op.add_column(
            sa.Column("sessions_valid_after", DateTimeUTC(timezone=True), nullable=True)
        )
        batch_op.add_column(sa.Column("email", sa.String(254), nullable=True))

    db = op.get_bind()
    subjects = db.execute(
        sa.select(
            SUBJECTS.c.id,
            SUBJECTS.c.email,
            SUBJECTS.c.hashed_password,
            SUBJECTS.c.is_active,
        ).where(SUBJECTS.c.id.in_(sa.select(USERS.c.subject_id)))
    ).all()
    for subject in subjects:
        db.execute(
            USERS.update()
            .where(USERS.c.subject_id == subject.id)
            .values(
                email=subject.email,
                password_hash=subject.hashed_password or "",
                is_active=subject.is_active,
            )
        )

    with op.batch_alter_table("user") as batch_op:
        batch_op.drop_constraint(
            batch_op.f("fk_user_subject_id_subjects"), type_="foreignkey"
        )
        batch_op.drop_constraint(batch_op.f("uq_user_subject_id"), type_="unique")
        batch_op.alter_column("is_active", existing_type=sa.Boolean(), nullable=False)
        batch_op.alter_column(
            "password_hash", existing_type=sa.String(256), nullable=False
        )
        batch_op.alter_column("email", existing_type=sa.String(254), nullable=False)
        batch_op.create_unique_constraint(batch_op.f("uq_user_email"), ["email"])
        batch_op.drop_column("subject_id")

    # The subjects were the users': NeoZen's own migrations stay as they are.
    db.execute(SUBJECTS.delete().where(SUBJECTS.c.id.in_([s.id for s in subjects])))
