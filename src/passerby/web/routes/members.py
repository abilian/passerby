"""An organization's members, and invitations to it."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any, Literal, get_args
from uuid import UUID  # noqa: TC003 - Litestar reads it at runtime

from dishka.integrations.litestar import FromDishka, inject
from litestar import Controller, Request, get, post
from litestar.exceptions import NotFoundException
from litestar.params import FromPath  # noqa: TC002 - Litestar reads it at runtime
from litestar.response import Redirect, Template
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: TC002 - Dishka

from passerby.accounts.models import User, normalize_email
from passerby.accounts.roles import MemberRole, Permission
from passerby.accounts.users import MAX_ORGANIZATION_NAME
from passerby.config import Settings  # noqa: TC001 - Dishka
from passerby.mail import message as mail_message, send as send_mail
from passerby.organizations.access import Access
from passerby.organizations.members import Members, MembersError
from passerby.web.auth.guards import auth_guard, get_current_user
from passerby.web.forms import INVITATIONS, FormBody
from passerby.web.routes.share import PRIVATE_PAGE
from passerby.web.ui import Sidebar  # noqa: TC001 - Dishka

if TYPE_CHECKING:
    from neozen.storage.sqlalchemy.models import Organization

# The roles as the pages name them, and what each is for.
ROLES = {
    MemberRole.VIEWER: ("Viewer", "reads the reports"),
    MemberRole.EDITOR: ("Editor", "creates projects, sets them up and shares them"),
    MemberRole.OWNER: ("Owner", "deletes projects and manages the members, too"),
}
# An owner is made from a member: NeoZen invites none.
InvitedRole = Literal["viewer", "editor"]


@dataclass
class InvitationForm:
    email: str
    role: InvitedRole = "viewer"


@dataclass
class RoleForm:
    role: MemberRole


@dataclass
class NameForm:
    name: str


async def get_organization(
    members: Members, organization_id: str, user: User
) -> Organization:
    """One the user belongs to: another's isn't confirmed to exist."""
    try:
        return await members.organization(organization_id, user)
    except MembersError as e:
        raise NotFoundException(detail="No such organization") from e


async def get_member(db: AsyncSession, user_id: UUID) -> User:
    member = await db.get(User, user_id)
    if member is None:
        raise NotFoundException(detail="No such account")
    return member


def members_url(organization: Organization) -> str:
    return f"/members/{organization.id}/"


async def members_page(
    db: AsyncSession,
    user: User,
    sidebar: Sidebar,
    members: Members,
    organization: Organization,
    **context: Any,
) -> Template:
    """Who belongs to the organization, for its members; for its owners, who
    is invited, and what changes it. An error was refused: nothing read here
    is to be saved."""
    manages = await Access(db).may_in(user, Permission.INVITE, organization.id)
    return Template(
        "members.html",
        context={
            "user": user,
            "sidebar": sidebar,
            "organization": organization,
            "members": await members.members(organization),
            "invitations": await members.invitations(organization) if manages else [],
            "manages": manages,
            "roles": ROLES,
            "invited_roles": [MemberRole(r) for r in get_args(InvitedRole)],
            **context,
        },
        status_code=400 if context.get("error") else 200,
    )


class MembersController(Controller):
    path = "/members/{organization_id:str}"
    guards = [auth_guard]  # noqa: RUF012
    include_in_schema = False  # pages, not the API: /docs is the API's

    @get("/")
    @inject
    async def list_members(
        self,
        organization_id: FromPath[str],
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        members: FromDishka[Members],
        db: FromDishka[AsyncSession],
    ) -> Template:
        organization = await get_organization(members, organization_id, user)
        return await members_page(db, user, sidebar, members, organization)

    @post("/name")
    @inject
    async def rename(
        self,
        organization_id: FromPath[str],
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        members: FromDishka[Members],
        db: FromDishka[AsyncSession],
        data: Annotated[NameForm, FormBody],
    ) -> Redirect | Template:
        organization = await get_organization(members, organization_id, user)
        # One line: it goes in the subject of invitations.
        name = " ".join(data.name.split())[:MAX_ORGANIZATION_NAME]
        if not name:
            return await members_page(
                db, user, sidebar, members, organization, error="The name is required."
            )
        await members.rename(organization, name, by=user)
        return Redirect(path=members_url(organization))

    @post("/invitations/", status_code=200, middleware=[INVITATIONS.middleware])
    @inject
    async def invite(
        self,
        request: Request,
        organization_id: FromPath[str],
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        members: FromDishka[Members],
        db: FromDishka[AsyncSession],
        settings: FromDishka[Settings],
        data: Annotated[InvitationForm, FormBody],
    ) -> Template:
        """Invite someone, by email where the instance sends mail. The link is
        shown too, once, to pass on: it lets in nobody but the address's
        account."""
        organization = await get_organization(members, organization_id, user)
        try:
            token = await members.invite(
                organization, data.email, MemberRole(data.role), by=user
            )
        except ValueError as e:
            return await members_page(
                db, user, sidebar, members, organization, error=str(e), form=data
            )
        base = settings.public_url or str(request.base_url)
        link = f"{base.rstrip('/')}/invitations/{token}/"
        email = normalize_email(data.email)
        # Not a link made from the request, whose address is the sender's word.
        mailed = bool(settings.public_url and settings.sends_mail) and (
            await mail_invitation(settings, email, user, organization, link)
        )
        return await members_page(
            db, user, sidebar, members, organization,
            link=link, link_for=email, mailed=mailed,
        )  # fmt: skip

    @post("/invitations/{invitation_id:str}/delete")
    @inject
    async def withdraw(
        self,
        organization_id: FromPath[str],
        invitation_id: FromPath[str],
        user: FromDishka[User],
        members: FromDishka[Members],
    ) -> Redirect:
        organization = await get_organization(members, organization_id, user)
        await members.withdraw(organization, invitation_id, by=user)
        return Redirect(path=members_url(organization))

    @post("/{user_id:uuid}/role")
    @inject
    async def set_role(
        self,
        organization_id: FromPath[str],
        user_id: FromPath[UUID],
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        members: FromDishka[Members],
        db: FromDishka[AsyncSession],
        data: Annotated[RoleForm, FormBody],
    ) -> Redirect | Template:
        organization = await get_organization(members, organization_id, user)
        member = await get_member(db, user_id)
        try:
            await members.set_role(organization, member, data.role, by=user)
        except MembersError as e:
            return await members_page(
                db, user, sidebar, members, organization, error=str(e)
            )
        return Redirect(path=members_url(organization))

    @post("/{user_id:uuid}/delete")
    @inject
    async def remove(
        self,
        organization_id: FromPath[str],
        user_id: FromPath[UUID],
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        members: FromDishka[Members],
        db: FromDishka[AsyncSession],
    ) -> Redirect | Template:
        """Remove a member, or leave."""
        organization = await get_organization(members, organization_id, user)
        member = await get_member(db, user_id)
        try:
            await members.remove(organization, member, by=user)
        except MembersError as e:
            return await members_page(
                db, user, sidebar, members, organization, error=str(e)
            )
        left = member.id == user.id
        return Redirect(path="/dashboard/" if left else members_url(organization))


async def mail_invitation(
    settings: Settings, to: str, by: User, organization: Organization, link: str
) -> bool:
    """Whether the mail went: the link is on the page in any case."""
    text = (
        f"{by.email} invites you to {organization.name}, on Passerby.\n\n"
        f"To accept, open this link within a week, and sign in as {to}:\n\n{link}\n"
    )
    subject = f"{by.email} invites you to {organization.name}"
    try:
        await send_mail(settings, mail_message(settings, to, subject, text))
    except OSError:  # smtplib's errors, and the relay unreachable
        return False
    return True


class InvitationsController(Controller):
    path = "/invitations/{token:str}"
    include_in_schema = False

    @get("/")
    @inject
    async def invitation(
        self, request: Request, token: FromPath[str], members: FromDishka[Members]
    ) -> Template:
        """What the link offers, for whoever opens it: accepting takes the
        account it was sent to."""
        context: dict[str, Any]
        try:
            context = {"offer": await members.offer(token)}
        except MembersError as e:
            context = {"error": str(e)}
        return Template(
            "invitation.html",
            context={
                **context,
                "user": get_current_user(request),
                "token": token,
                "roles": ROLES,
            },
            status_code=404 if "error" in context else 200,
            headers=PRIVATE_PAGE,
        )

    @post("/", guards=[auth_guard], status_code=200)
    @inject
    async def accept(
        self,
        token: FromPath[str],
        user: FromDishka[User],
        members: FromDishka[Members],
    ) -> Redirect | Template:
        try:
            await members.accept(token, user)
        except MembersError as e:
            # A success, for the database: one the inviter may no longer give
            # is revoked.
            context = {"error": str(e), "user": user}
            return Template("invitation.html", context=context, headers=PRIVATE_PAGE)
        return Redirect(path="/dashboard/")
