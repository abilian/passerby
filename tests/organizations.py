"""Organizations and roles, written as NeoZen writes them, for the tests that
have a synchronous session."""

from __future__ import annotations

from typing import TYPE_CHECKING

from neozen.core.authz import OWNER_ROLE, ScopeType
from neozen.core.crypto import generate_token
from neozen.core.utils import generate_id
from neozen.storage.sqlalchemy.models import (
    Organization,
    OrganizationMembership,
    RoleAssignment,
)
from sqlalchemy import select

from passerby.accounts.roles import ROLE_IDS, MemberRole
from passerby.db import utcnow

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from passerby.accounts.models import User
    from passerby.projects.models import Project


def give_role(
    db: Session,
    user: User,
    role: str,
    *,
    organization_id: str | None = None,
    project: Project | None = None,
) -> None:
    """A role in an organization, whose member the user becomes, or on one
    project."""
    if organization_id is not None and not db.get(
        OrganizationMembership, (organization_id, user.subject_id)
    ):
        db.add(
            OrganizationMembership(
                organization_id=organization_id,
                subject_id=user.subject_id,
                joined_at=utcnow(),
            )
        )
    db.add(
        RoleAssignment(
            id=generate_token(prefix="role_"),
            subject_id=user.subject_id,
            role_id=ROLE_IDS[role],
            scope_type=ScopeType.RESOURCE if project else ScopeType.ORGANIZATION,
            scope_id=str(project.id) if project else organization_id,
            resource_type="project" if project else None,
            granted_at=utcnow(),
        )
    )
    db.commit()


def make_organization(db: Session, owner: User, name: str) -> str:
    """Another organization, owned by the user; its id."""
    organization = Organization(id=generate_id(), name=name, slug=generate_id())
    db.add(organization)
    db.flush()
    give_role(db, owner, MemberRole.OWNER, organization_id=organization.id)
    return organization.id


def organization_of(db: Session, user: User) -> str:
    """The id of the first organization the user owns; their own, made here
    as passerby.accounts.users does, for someone who owns none."""
    found = db.scalar(
        select(RoleAssignment.scope_id)
        .where(
            RoleAssignment.subject_id == user.subject_id,
            RoleAssignment.role_id == ROLE_IDS[OWNER_ROLE],
        )
        .order_by(RoleAssignment.granted_at)
    )
    return found or make_organization(db, user, user.username)
