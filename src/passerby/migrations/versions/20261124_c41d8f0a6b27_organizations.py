"""organizations: projects belong to one, NeoZen's, and who reads or sets
them up is NeoZen's roles there, or on one project. Administrators get a role
of ours, which opens no project

Revision ID: c41d8f0a6b27
Revises: 7c3d9e21f0ab
Create Date: 2026-11-24 19:00:00
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

import sqlalchemy as sa
from advanced_alchemy.types import GUID, DateTimeUTC
from alembic import op
from neozen.core.authz.models import ScopeType
from neozen.core.crypto import generate_token
from neozen.core.utils import generate_id

revision = "c41d8f0a6b27"
down_revision = "7c3d9e21f0ab"
branch_labels = None
depends_on = None

# The tables as this migration sees them, whatever the models become.
USERS = sa.table(
    "user",
    sa.column("id", GUID(length=16)),
    sa.column("subject_id", sa.String(64)),
    sa.column("username", sa.String(150)),
)
PROJECTS = sa.table(
    "project",
    sa.column("id", GUID(length=16)),
    sa.column("owner_id", GUID(length=16)),
    sa.column("organization_id", sa.String(64)),
)
VIEWERS = sa.table(
    "project_viewer",
    sa.column("id", GUID(length=16)),
    sa.column("project_id", GUID(length=16)),
    sa.column("user_id", GUID(length=16)),
    sa.column("created_at", DateTimeUTC(timezone=True)),
    sa.column("updated_at", DateTimeUTC(timezone=True)),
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
    sa.column("scope_id", sa.String(64)),
    sa.column("resource_type", sa.String(64)),
    sa.column("granted_at", sa.DateTime(timezone=True)),
)
ORGANIZATIONS = sa.table(
    "organizations",
    sa.column("id", sa.String(64)),
    sa.column("name", sa.String(128)),
    sa.column("slug", sa.String(64)),
    sa.column("plan", sa.String(32)),
    sa.column("is_active", sa.Boolean()),
    sa.column("settings_json", sa.Text()),
    sa.column("created_at", DateTimeUTC(timezone=True)),
    sa.column("updated_at", DateTimeUTC(timezone=True)),
)
MEMBERSHIPS = sa.table(
    "organization_memberships",
    sa.column("organization_id", sa.String(64)),
    sa.column("subject_id", sa.String(64)),
    sa.column("joined_at", sa.DateTime(timezone=True)),
)

# As passerby.accounts.roles.ROLE_ROWS has them.
SUPERUSER = "builtin:superuser"
ADMINISTRATOR = "analytics:administrator"
VIEWER = "analytics:viewer"
EDITOR = "analytics:editor"
OWNER = "builtin:organization:owner"
# NeoZen's permissions of an owner, and ours.
OWNER_PERMISSIONS = ["access:*", "member:*", "organization:*", "project:*"]
ROLE_ROWS = [
    {
        "id": ADMINISTRATOR,
        "name": "administrator",
        "description": "Manages the instance",
        "permissions": "instance:read,instance:manage",
        "is_system": True,
    },
    {
        "id": VIEWER,
        "name": "viewer",
        "description": "Reads the reports",
        "permissions": "project:read",
        "is_system": False,
    },
    {
        "id": EDITOR,
        "name": "editor",
        "description": "Creates and sets up projects, and shares them",
        "permissions": "project:read,project:update,project:create,access:grant,access:revoke",
        "is_system": False,
    },
    {
        "id": OWNER,
        "name": "organization:owner",
        "description": "Owner of an organization",
        "permissions": ",".join(OWNER_PERMISSIONS),
        "is_system": True,
    },
]


def upgrade() -> None:
    db = op.get_bind()
    now = datetime.now(UTC)
    _add_roles(db, now)
    # NeoZen's `superuser` passes every check, in every organization.
    db.execute(
        ASSIGNMENTS.update()
        .where(ASSIGNMENTS.c.role_id == SUPERUSER)
        .values(role_id=ADMINISTRATOR)
    )

    with op.batch_alter_table("project") as batch_op:
        batch_op.add_column(sa.Column("organization_id", sa.String(64), nullable=True))
    for user in db.execute(
        sa.select(USERS.c.id, USERS.c.subject_id, USERS.c.username)
    ).all():
        organization_id = _personal_organization(db, user, now)
        db.execute(
            PROJECTS.update()
            .where(PROJECTS.c.owner_id == user.id)
            .values(organization_id=organization_id)
        )
    for viewer in db.execute(
        sa.select(USERS.c.subject_id, VIEWERS.c.project_id, VIEWERS.c.created_at).join(
            VIEWERS, VIEWERS.c.user_id == USERS.c.id
        )
    ).all():
        _assign(
            db,
            viewer.subject_id,
            VIEWER,
            viewer.created_at,
            scope_type=ScopeType.RESOURCE,
            scope_id=str(viewer.project_id),
            resource_type="project",
        )

    with op.batch_alter_table("project") as batch_op:
        batch_op.alter_column(
            "organization_id", existing_type=sa.String(64), nullable=False
        )
        batch_op.create_index(
            batch_op.f("ix_project_organization_id"), ["organization_id"]
        )
        batch_op.create_foreign_key(
            batch_op.f("fk_project_organization_id_organizations"),
            "organizations",
            ["organization_id"],
            ["id"],
        )
        batch_op.drop_constraint(
            batch_op.f("fk_project_owner_id_user"), type_="foreignkey"
        )
        batch_op.drop_column("owner_id")
    op.drop_table("project_viewer")


def _add_roles(db: sa.Connection, now: datetime) -> None:
    """The roles' rows. NeoZen's console may have added its owner's already:
    it gets the permissions it misses, and loses none."""
    held = dict(db.execute(sa.select(ROLES.c.id, ROLES.c.permissions)).tuples().all())
    for row in ROLE_ROWS:
        if row["id"] not in held:
            db.execute(ROLES.insert().values(**row, created_at=now, updated_at=now))
    if OWNER in held:
        permissions = {*held[OWNER].split(","), *OWNER_PERMISSIONS} - {""}
        db.execute(
            ROLES.update()
            .where(ROLES.c.id == OWNER)
            .values(permissions=",".join(sorted(permissions)))
        )


def _personal_organization(db: sa.Connection, user: sa.Row, now: datetime) -> str:
    """An account's own organization, as passerby.accounts.users makes it."""
    organization_id = generate_id()
    db.execute(
        ORGANIZATIONS.insert().values(
            id=organization_id,
            name=user.username[:128],
            slug=user.id.hex,
            plan="free",
            is_active=True,
            settings_json="{}",
            created_at=now,
            updated_at=now,
        )
    )
    db.execute(
        MEMBERSHIPS.insert().values(
            organization_id=organization_id, subject_id=user.subject_id, joined_at=now
        )
    )
    _assign(
        db,
        user.subject_id,
        OWNER,
        now,
        scope_type=ScopeType.ORGANIZATION,
        scope_id=organization_id,
    )
    return organization_id


def _assign(
    db: sa.Connection, subject_id: str, role_id: str, now: datetime, **scope: object
) -> None:
    db.execute(
        ASSIGNMENTS.insert().values(
            id=generate_token(prefix="role_"),
            subject_id=subject_id,
            role_id=role_id,
            granted_at=now,
            **scope,
        )
    )


def downgrade() -> None:
    """A project goes back to its organization's first owner; those who read
    it, its viewers. What an editor, or another owner, had is lost."""
    op.create_table(
        "project_viewer",
        sa.Column("id", GUID(length=16), nullable=False),
        sa.Column("project_id", GUID(length=16), nullable=False),
        sa.Column("user_id", GUID(length=16), nullable=False),
        sa.Column("sa_orm_sentinel", sa.Integer(), nullable=True),
        sa.Column("created_at", DateTimeUTC(timezone=True), nullable=False),
        sa.Column("updated_at", DateTimeUTC(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["project.id"],
            name=op.f("fk_project_viewer_project_id_project"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["user.id"], name=op.f("fk_project_viewer_user_id_user")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_project_viewer")),
        sa.UniqueConstraint(
            "project_id", "user_id", name=op.f("uq_project_viewer_project_id")
        ),
    )
    with op.batch_alter_table("project_viewer") as batch_op:
        batch_op.create_index(
            batch_op.f("ix_project_viewer_project_id"), ["project_id"]
        )
        batch_op.create_index(batch_op.f("ix_project_viewer_user_id"), ["user_id"])
    with op.batch_alter_table("project") as batch_op:
        batch_op.add_column(sa.Column("owner_id", GUID(length=16), nullable=True))

    db = op.get_bind()
    now = datetime.now(UTC)
    held = (
        sa.select(ASSIGNMENTS.c.scope_id, USERS.c.id)
        .join(USERS, USERS.c.subject_id == ASSIGNMENTS.c.subject_id)
        .order_by(ASSIGNMENTS.c.granted_at, ASSIGNMENTS.c.id)
    )
    owners: dict[str, UUID] = {}
    for organization_id, user_id in db.execute(
        held.where(
            ASSIGNMENTS.c.role_id == OWNER,
            ASSIGNMENTS.c.scope_type == ScopeType.ORGANIZATION,
        )
    ).all():
        owners.setdefault(organization_id, user_id)
    for organization_id, user_id in owners.items():
        db.execute(
            PROJECTS.update()
            .where(PROJECTS.c.organization_id == organization_id)
            .values(owner_id=user_id)
        )
    for project_id, user_id in db.execute(
        held.where(
            ASSIGNMENTS.c.role_id == VIEWER,
            ASSIGNMENTS.c.scope_type == ScopeType.RESOURCE,
            ASSIGNMENTS.c.resource_type == "project",
        )
    ).all():
        db.execute(
            VIEWERS.insert().values(
                id=uuid4(),
                project_id=UUID(project_id),
                user_id=user_id,
                created_at=now,
                updated_at=now,
            )
        )

    db.execute(
        ASSIGNMENTS.update()
        .where(ASSIGNMENTS.c.role_id == ADMINISTRATOR)
        .values(role_id=SUPERUSER)
    )
    db.execute(
        ASSIGNMENTS.delete().where(ASSIGNMENTS.c.role_id.in_([VIEWER, EDITOR, OWNER]))
    )
    db.execute(ROLES.delete().where(ROLES.c.id.in_([ADMINISTRATOR, VIEWER, EDITOR])))

    with op.batch_alter_table("project") as batch_op:
        batch_op.alter_column("owner_id", existing_type=GUID(length=16), nullable=False)
        batch_op.create_foreign_key(
            batch_op.f("fk_project_owner_id_user"), "user", ["owner_id"], ["id"]
        )
        batch_op.drop_constraint(
            batch_op.f("fk_project_organization_id_organizations"), type_="foreignkey"
        )
        batch_op.drop_index(batch_op.f("ix_project_organization_id"))
        batch_op.drop_column("organization_id")
    db.execute(MEMBERSHIPS.delete())
    db.execute(ORGANIZATIONS.delete())
