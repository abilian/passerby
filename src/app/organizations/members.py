"""Who belongs to an organization, who else reads one of its projects, and
who is invited. NeoZen keeps them, and refuses what the person asking may not
do (`PermissionDenied`, a 403 page)."""

from __future__ import annotations

from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING
from uuid import UUID

from neozen.core.authz import RoleAssignmentNotFound, ScopeType, organization
from neozen.core.groups.invitations import InvitationConfig, InvitationError
from neozen.core.organizations import Grant, LastOwnerError, NotAMemberError
from neozen.storage.sqlalchemy.factories import invitation_service, organization_service
from neozen.storage.sqlalchemy.models import (
    Organization,
    OrganizationMembership,
    RoleAssignment,
)
from sqlalchemy import select

from app.accounts.models import Subject, User, as_utc, parse_email
from app.accounts.roles import ROLE_IDS, MemberRole, Permission
from app.db import utcnow
from app.organizations.access import in_force, project_scope, scopes_of
from app.projects.models import Project

if TYPE_CHECKING:
    from collections.abc import Collection, Generator
    from datetime import datetime

    from neozen.core.authz import Scope
    from neozen.storage.sqlalchemy.models import Invitation
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.config import Settings

INVITATION_LASTS = timedelta(days=7)
ROLES_BY_ID = {ROLE_IDS[role]: role for role in MemberRole}


class MembersError(ValueError):
    """What was asked can't be done; the message says why."""


@dataclass(frozen=True)
class Member:
    """Someone who belongs to an organization, and their role there: none if
    it expired, or was taken back outside the app."""

    user: User
    role: MemberRole | None


@dataclass(frozen=True)
class Invited:
    """A pending invitation, as the organization's owners see it."""

    id: str
    email: str
    role: MemberRole
    expires_at: datetime


@dataclass(frozen=True)
class Offer:
    """An invitation, as the person invited sees it."""

    organization: Organization
    role: MemberRole
    email: str
    invited_by: str  # an email; empty if the account is gone


class Members:
    """Members, guests and invitations, in the caller's database session."""

    def __init__(self, db: AsyncSession, settings: Settings) -> None:
        self._db = db
        self._organizations = organization_service(db, resources_in=self._projects_in)
        self._invitations = invitation_service(
            db,
            InvitationConfig(token_lifetime=INVITATION_LASTS),
            settings.secret_key,
            self._organizations,
        )

    async def _projects_in(
        self, organization_id: str, held: Collection[Scope]
    ) -> list[Scope]:
        """Which of these projects are the organization's: the roles someone
        holds on them go with their membership."""
        its = await self._db.scalars(
            select(Project.id).where(
                Project.id.in_([UUID(scope.id) for scope in held]),
                Project.organization_id == organization_id,
            )
        )
        return [project_scope(project_id) for project_id in its]

    # ----- Organizations -----

    async def organizations_of(self, user: User) -> list[Organization]:
        """Those the user belongs to, by name."""
        return await self._organizations.organizations_of(user.subject_id)

    async def organization(self, organization_id: str, user: User) -> Organization:
        """One the user belongs to; MembersError if it isn't."""
        for found in await self.organizations_of(user):
            if found.id == organization_id:
                return found
        msg = "You don't belong to this organization"
        raise MembersError(msg)

    async def rename(self, found: Organization, name: str, *, by: User) -> None:
        await self._require(Permission.RENAME, found, by)
        found.name = name

    # ----- Members -----

    async def members(self, found: Organization) -> list[Member]:
        """Everyone who belongs to it, by email."""
        roles = {
            subject_id: ROLES_BY_ID[role_id]
            for subject_id, role_id in await self._db.execute(
                select(RoleAssignment.subject_id, RoleAssignment.role_id).where(
                    RoleAssignment.scope_type == ScopeType.ORGANIZATION,
                    RoleAssignment.scope_id == found.id,
                    RoleAssignment.role_id.in_(ROLES_BY_ID),
                    in_force(),
                )
            )
        }
        users = await self._db.scalars(
            select(User)
            .join(
                OrganizationMembership,
                OrganizationMembership.subject_id == User.subject_id,
            )
            .join(User.subject)
            .where(OrganizationMembership.organization_id == found.id)
            .order_by(Subject.email)
        )
        return [Member(user, roles.get(user.subject_id)) for user in users]

    async def set_role(
        self, found: Organization, user: User, role: MemberRole, *, by: User
    ) -> None:
        """Change a member's role: one at a time, in place of any other. The
        first step is refused or allowed, before anything is written; the
        others follow from it."""
        if not await self._organizations.is_member(found.id, user.subject_id):
            raise _not_a_member()
        scope, subject_id = organization(found.id), user.subject_id
        if role is MemberRole.OWNER:
            await self._organizations.add_owner(
                found.id, subject_id, actor_id=by.subject_id
            )
        elif subject_id in await self._organizations.owners(found.id):
            with _refusals():
                await self._organizations.remove_owner(
                    found.id, subject_id, actor_id=by.subject_id
                )
            await self._organizations.grant(scope, subject_id, role, actor_id=None)
        else:
            await self._organizations.grant(
                scope, subject_id, role, actor_id=by.subject_id
            )
        for other in {MemberRole.VIEWER, MemberRole.EDITOR} - {role}:
            with suppress(RoleAssignmentNotFound):
                await self._organizations.revoke(
                    scope, subject_id, other, actor_id=None
                )

    async def remove(self, found: Organization, user: User, *, by: User) -> None:
        """End a membership, one's own included: with it go the roles in the
        organization and on its projects."""
        with _refusals():
            await self._organizations.remove_member(
                found.id, user.subject_id, actor_id=by.subject_id
            )

    # ----- Invitations -----

    async def invitations(self, found: Organization) -> list[Invited]:
        """Those still waiting for an answer, the first to expire first."""
        return sorted(
            [
                Invited(pending.id, pending.email, role, as_utc(pending.expires_at))
                for pending in await self._pending(found)
                for role in await self._offered(pending)
            ],
            key=lambda invited: invited.expires_at,
        )

    async def invite(
        self, found: Organization, email: str, role: MemberRole, *, by: User
    ) -> str:
        """Invite someone, with a role; the link's token, which nothing else
        keeps. Invited again, they get another link: the first stops working."""
        email = parse_email(email)
        if email in {member.user.email for member in await self.members(found)}:
            msg = f"{email} is a member already: change their role in the list."
            raise MembersError(msg)
        _, token = await self._invitations.create_invitation(
            email,
            invited_by=by.subject_id,
            organization_id=found.id,
            as_member=True,
            grants=[Grant(role, organization(found.id))],
        )
        return token

    async def withdraw(
        self, found: Organization, invitation_id: str, *, by: User
    ) -> None:
        await self._require(Permission.INVITE, found, by)
        if invitation_id in {pending.id for pending in await self._pending(found)}:
            await self._invitations.revoke_invitation(invitation_id)

    async def offer(self, token: str) -> Offer:
        """What an invitation's link offers; MembersError if it doesn't any
        more."""
        try:
            invitation = await self._invitations.validate_token(token)
        except InvitationError as e:
            raise _gone() from e
        found = await self._db.scalar(
            select(Organization).where(Organization.id == invitation.organization_id)
        )
        roles = await self._offered(invitation)
        if found is None or not roles:  # the organization is gone
            raise _gone()
        invited_by = await self._db.scalar(
            select(Subject.email).where(Subject.id == invitation.invited_by)
        )
        return Offer(found, roles[0], invitation.email, invited_by or "")

    async def accept(self, token: str, user: User) -> Offer:
        """Join the organization. The address is the one invited: an
        administrator wrote the account's, or the identity provider verified
        it, so NeoZen's own verification isn't asked for."""
        offer = await self.offer(token)
        if user.email != offer.email:
            msg = f"This invitation was sent to {offer.email}."
            raise MembersError(msg)
        try:
            await self._invitations.accept(
                token, subject_id=user.subject_id, any_email=True
            )
        except InvitationError as e:
            raise _gone() from e
        return offer

    # ----- Guests: people who read one project -----

    async def add_guest(self, project: Project, user: User, *, by: User) -> None:
        await self._organizations.grant(
            project_scope(project.id),
            user.subject_id,
            MemberRole.VIEWER,
            actor_id=by.subject_id,
            within=scopes_of(project),
        )

    async def remove_guest(self, project: Project, user: User, *, by: User) -> None:
        """Take it back; from someone who lost it meanwhile, it is as good."""
        with suppress(RoleAssignmentNotFound):
            await self._organizations.revoke(
                project_scope(project.id),
                user.subject_id,
                MemberRole.VIEWER,
                actor_id=by.subject_id,
                within=scopes_of(project),
            )

    async def forget(self, project: Project) -> None:
        """Take back every role on a project that is being deleted."""
        await self._organizations.revoke_in(project_scope(project.id))

    # ----- What the above needs -----

    async def _require(
        self, permission: Permission, found: Organization, by: User
    ) -> None:
        await self._organizations.authorization.require_permission(
            by.subject_id, permission, scopes=[organization(found.id)]
        )

    async def _pending(self, found: Organization) -> list[Invitation]:
        """NeoZen counts as pending those that expired unanswered."""
        return [
            pending
            for pending in await self._invitations.list_pending_for_organization(
                found.id
            )
            if as_utc(pending.expires_at) > utcnow()
        ]

    async def _offered(self, invitation: Invitation) -> list[MemberRole]:
        """The role it gives in the organization: one, as `invite` makes it."""
        return [
            MemberRole(grant.role)
            for grant in await self._invitations.grants_of(invitation)
        ]


@contextmanager
def _refusals() -> Generator[None]:
    """NeoZen's refusals that a page shows, rather than a 403."""
    try:
        yield
    except LastOwnerError as e:
        msg = "This is the only owner: make someone else one first."
        raise MembersError(msg) from e
    except NotAMemberError as e:
        raise _not_a_member() from e


def _not_a_member() -> MembersError:
    return MembersError("This person isn't a member any more.")


def _gone() -> MembersError:
    return MembersError("This invitation isn't valid any more: ask for another.")
