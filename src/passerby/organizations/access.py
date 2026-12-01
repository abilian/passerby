"""Who may do what with which project: the roles NeoZen keeps, in a project's
organization or on the project itself.

A global role opens no project: administrators run the instance, and read
the projects of the organizations they belong to.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID
from zoneinfo import ZoneInfo

from neozen.core.authz import ScopeType, organization, resource
from neozen.storage.sqlalchemy.factories import role_service
from neozen.storage.sqlalchemy.models import (
    Organization,
    OrganizationMembership,
    RoleAssignment,
)
from sqlalchemy import case, func, or_, select

from passerby.accounts.models import Subject, User
from passerby.accounts.roles import ROLE_IDS, MemberRole, Permission
from passerby.db import utcnow
from passerby.projects.models import Project

if TYPE_CHECKING:
    from collections.abc import Collection

    from neozen.core.authz import GrantedScopes, Scope
    from sqlalchemy import ColumnElement
    from sqlalchemy.ext.asyncio import AsyncSession

# How NeoZen calls what our roles on one project are on.
PROJECT = "project"


def project_scope(project_id: UUID) -> Scope:
    """Where a role on one project applies."""
    return resource(PROJECT, str(project_id))


def scopes_of(project: Project) -> list[Scope]:
    """Where a role opens the project, both read from its row."""
    return [project_scope(project.id), organization(project.organization_id)]


def in_force() -> ColumnElement[bool]:
    """A role counts until it expires. NeoZen lists what one person holds, and
    not who holds what: the queries here and in `members` do."""
    return or_(
        RoleAssignment.expires_at.is_(None), RoleAssignment.expires_at > utcnow()
    )


class Access:
    """What accounts may do, in the caller's database session. Each answer
    is kept: one of these lasts a request, or a job's run."""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db
        self._roles = role_service(db)
        self._granted: dict[tuple[str, Permission], GrantedScopes] = {}

    async def may(self, user: User, permission: Permission, project: Project) -> bool:
        granted = await self._where(user, permission)
        return (
            project.organization_id in granted.organizations
            or str(project.id) in granted.resources
        )

    async def projects(self, user: User, permission: Permission) -> ColumnElement[bool]:
        """The projects the user may do this with, as a query's condition."""
        granted = await self._where(user, permission)
        return or_(
            Project.organization_id.in_(granted.organizations),
            Project.id.in_([UUID(project_id) for project_id in granted.resources]),
        )

    async def may_in(
        self, user: User, permission: Permission, organization_id: str
    ) -> bool:
        granted = await self._where(user, permission)
        return organization_id in granted.organizations

    async def organizations(
        self, user: User, permission: Permission
    ) -> list[Organization]:
        """The user's organizations they may do this in, the one they joined
        first (their own) at the top."""
        granted = await self._where(user, permission)
        return list(
            await self._db.scalars(
                select(Organization)
                .join(
                    OrganizationMembership,
                    OrganizationMembership.organization_id == Organization.id,
                )
                .where(
                    OrganizationMembership.subject_id == user.subject_id,
                    Organization.id.in_(granted.organizations),
                )
                .order_by(OrganizationMembership.joined_at, Organization.id)
            )
        )

    async def project(self, project_id: UUID) -> Project | None:
        return await self._db.get(Project, project_id)

    async def _where(self, user: User, permission: Permission) -> GrantedScopes:
        key = user.subject_id, permission
        if key not in self._granted:
            self._granted[key] = await self._roles.scopes_granting(
                user.subject_id, permission, resource_type=PROJECT
            )
        return self._granted[key]


async def editors(
    db: AsyncSession, organization_ids: Collection[str]
) -> dict[str, list[User]]:
    """Who sets up each organization's projects: its owners, then its
    editors, the longest-standing first. Deactivated accounts are among them:
    an organization keeps its first owner's timezone."""
    owner = RoleAssignment.role_id == ROLE_IDS[MemberRole.OWNER]
    editor = RoleAssignment.role_id == ROLE_IDS[MemberRole.EDITOR]
    rows = await db.execute(
        select(Organization.id, User)
        .join(RoleAssignment, RoleAssignment.scope_id == Organization.id)
        .join(User, User.subject_id == RoleAssignment.subject_id)
        .where(
            RoleAssignment.scope_type == ScopeType.ORGANIZATION,
            Organization.id.in_(organization_ids),
            or_(owner, editor),
            in_force(),
        )
        .order_by(
            case((owner, 0), else_=1), RoleAssignment.granted_at, RoleAssignment.id
        )
    )
    found: dict[str, list[User]] = {o: [] for o in organization_ids}
    for organization_id, user in rows.tuples():
        if user not in found[organization_id]:  # an owner may be an editor too
            found[organization_id].append(user)
    return found


async def guests(db: AsyncSession, project: Project) -> list[User]:
    """Who reads the project by a role on it alone, by email."""
    scope = project_scope(project.id)
    return list(
        await db.scalars(
            select(User)
            .join(RoleAssignment, RoleAssignment.subject_id == User.subject_id)
            .join(User.subject)
            .where(
                RoleAssignment.role_id == ROLE_IDS[MemberRole.VIEWER],
                RoleAssignment.scope_type == scope.type,
                RoleAssignment.scope_id == scope.id,
                RoleAssignment.resource_type == scope.resource_type,
                in_force(),
            )
            .order_by(Subject.email)
        )
    )


async def owned_projects(db: AsyncSession) -> dict[UUID, int]:
    """How many projects each user's organizations have, those they own."""
    rows = await db.execute(
        select(User.id, func.count(Project.id))
        .join(RoleAssignment, RoleAssignment.subject_id == User.subject_id)
        .join(Project, Project.organization_id == RoleAssignment.scope_id)
        .where(
            RoleAssignment.role_id == ROLE_IDS[MemberRole.OWNER],
            RoleAssignment.scope_type == ScopeType.ORGANIZATION,
            in_force(),
        )
        .group_by(User.id)
    )
    return dict(rows.tuples().all())  # a list: a result has keys(), as a mapping


def first_timezone(people: list[User]) -> ZoneInfo:
    """The timezone an organization's days are in: its first owner's."""
    return ZoneInfo(people[0].timezone if people else "UTC")
