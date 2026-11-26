"""The roles, as NeoZen keeps them: the instance's, held everywhere, and
those held in an organization, or on one project."""

from __future__ import annotations

from enum import StrEnum
from typing import TypedDict

from neozen.core.authz.models import BUILTIN_ROLES, OWNER_ROLE


class Role(StrEnum):
    """The instance's roles. They run the instance, and open no project: an
    administrator reads those of the organizations they belong to, as anyone
    does. (NeoZen's own `superuser` would open every one: nobody holds it.)"""

    STAFF = "staff"  # sees how the instance runs (/admin/health)
    ADMINISTRATOR = "administrator"  # and manages accounts and the rules


class MemberRole(StrEnum):
    """The roles in an organization, over all its projects. A viewer's may
    be given on one project too, to someone outside the organization."""

    VIEWER = "viewer"
    EDITOR = "editor"
    OWNER = OWNER_ROLE


class Permission(StrEnum):
    """What a role lets one do: with a project, or in an organization."""

    READ = "project:read"  # its report
    UPDATE = "project:update"  # its settings, visit log and share links
    CREATE = "project:create"
    DELETE = "project:delete"
    INVITE = "member:invite"
    RENAME = "organization:update"


class StoredRole(TypedDict):
    """A row of NeoZen's `roles` table."""

    id: str
    name: str
    description: str
    permissions: str  # separated by commas
    is_system: bool


def _row(
    role: StrEnum, description: str, *permissions: str, is_system: bool
) -> StoredRole:
    return {
        "id": f"analytics:{role}",
        "name": str(role),
        "description": description,
        "permissions": ",".join(permissions),
        "is_system": is_system,
    }


_OWNER = BUILTIN_ROLES[OWNER_ROLE]

# The rows of NeoZen's `roles` table for them: the migrations add them, as do
# the tests' tables. A system role is one NeoZen gives in no organization.
ROLE_ROWS: list[StoredRole] = [
    _row(
        Role.ADMINISTRATOR,
        "Manages the instance",
        "instance:read",
        "instance:manage",
        is_system=True,
    ),
    _row(Role.STAFF, "Sees how the instance runs", "instance:read", is_system=True),
    _row(MemberRole.VIEWER, "Reads the reports", Permission.READ, is_system=False),
    _row(
        MemberRole.EDITOR,
        "Creates and sets up projects, and shares them",
        Permission.READ,
        Permission.UPDATE,
        Permission.CREATE,
        "access:grant",
        "access:revoke",
        is_system=False,
    ),
    # NeoZen's, and every permission on the projects.
    {
        "id": _OWNER.id,
        "name": _OWNER.name,
        "description": _OWNER.description,
        "permissions": ",".join([*sorted(_OWNER.permissions), "project:*"]),
        "is_system": True,
    },
]
ROLE_IDS = {row["name"]: row["id"] for row in ROLE_ROWS}
