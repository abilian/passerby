"""Who else may read a project's report: people with an account, and share
links."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID  # noqa: TC003 - Litestar reads it at runtime

from dishka.integrations.litestar import FromDishka, inject
from litestar import Controller, post
from litestar.exceptions import NotFoundException
from litestar.params import FromPath  # noqa: TC002 - Litestar reads it at runtime
from litestar.response import Redirect, Template
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: TC002 - Dishka

from passerby.accounts.models import (
    User,
    normalize_email,
    parse_email,
    user_with_email,
)
from passerby.accounts.roles import Permission
from passerby.alerts.models import Frequency, ReportRecipient
from passerby.db import utcnow
from passerby.organizations.access import (
    Access,
    editors,
    first_timezone,
)
from passerby.organizations.members import Members  # noqa: TC001 - Dishka
from passerby.projects.models import (
    Project,  # noqa: TC001 - Dishka
)
from passerby.sharing.models import ShareLink
from passerby.web.auth.guards import (
    auth_guard,
)
from passerby.web.forms import (
    FormBody,
    FormError,
    parse_origins,
)
from passerby.web.routes.projects import settings_page, settings_url
from passerby.web.ui import Sidebar  # noqa: TC001 - Dishka


@dataclass
class ShareForm:
    label: str = ""


@dataclass
class EmbedForm:
    sites: str = ""


@dataclass
class PasswordForm:
    password: str = ""


# A share link's password: not an account's, but not guessed in a day.
MIN_LINK_PASSWORD = 8
EMBEDDED_LINK = (
    "A link with a password can't be embedded: a frame on another site can't "
    "keep it open. Use two links."
)


@dataclass
class GuestForm:
    email: str = ""


@dataclass
class RecipientForm:
    email: str = ""
    frequency: str = ""


# The addresses without an account a project's report may go to: enough
# for a client's team, not a mailing list.
MAX_RECIPIENTS = 20


class SharingController(Controller):
    path = "/projects"
    guards = [auth_guard]  # noqa: RUF012
    include_in_schema = False  # pages, not the API: /docs is the API's

    @post("/{project_id:uuid}/share/")
    @inject
    async def share(
        self,
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
        data: Annotated[ShareForm, FormBody],
    ) -> Redirect:
        """A new secret link to the project's report."""
        db.add(
            ShareLink(
                project_id=project.id,
                token=secrets.token_urlsafe(16),
                label=data.label.strip()[:100],
            )
        )
        return Redirect(path=settings_url(project, "sharing") + "#sharing")

    @post("/{project_id:uuid}/share/{link_id:uuid}/embed")
    @inject
    async def embed(
        self,
        link_id: FromPath[UUID],
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
        data: Annotated[EmbedForm, FormBody],
    ) -> Redirect | Template:
        """The sites whose pages may frame the link's report; none, no
        site may."""
        link = await db.scalar(
            select(ShareLink).where(
                ShareLink.id == link_id, ShareLink.project_id == project.id
            )
        )
        if link is None:
            raise NotFoundException(detail="No such link")
        embed_on, error = "", ""
        try:
            embed_on = parse_origins(data.sites)
        except FormError as e:
            error = str(e)
        if embed_on and link.password_hash:
            error = EMBEDDED_LINK
        if error:
            return await settings_page(
                db, user, sidebar, project, "sharing",
                embed_error=error, embed_link=str(link.id), status_code=400,
            )  # fmt: skip
        link.embed_on = embed_on
        return Redirect(path=settings_url(project, "sharing") + f"#link-{link.id}")

    @post("/{project_id:uuid}/share/{link_id:uuid}/password")
    @inject
    async def protect(
        self,
        link_id: FromPath[UUID],
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
        data: Annotated[PasswordForm, FormBody],
    ) -> Redirect | Template:
        """The password the link's pages ask for; empty, none. Whoever
        opened them before gives the new one."""
        link = await db.scalar(
            select(ShareLink).where(
                ShareLink.id == link_id, ShareLink.project_id == project.id
            )
        )
        if link is None:
            raise NotFoundException(detail="No such link")
        error = ""
        if data.password and len(data.password) < MIN_LINK_PASSWORD:
            error = f"A password has {MIN_LINK_PASSWORD} characters or more."
        elif data.password and link.embed_on:
            error = EMBEDDED_LINK
        if error:
            return await settings_page(
                db, user, sidebar, project, "sharing",
                embed_error=error, embed_link=str(link.id), status_code=400,
            )  # fmt: skip
        link.set_password(data.password)
        return Redirect(path=settings_url(project, "sharing") + f"#link-{link.id}")

    @post("/{project_id:uuid}/guests/")
    @inject
    async def add_guest(
        self,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        project: FromDishka[Project],
        access: FromDishka[Access],
        members: FromDishka[Members],
        db: FromDishka[AsyncSession],
        data: Annotated[GuestForm, FormBody],
    ) -> Redirect | Template:
        """Let someone with an account read the project's report. Whoever
        reads it already needs nothing more."""
        email = normalize_email(data.email)
        guest = await db.scalar(user_with_email(email))
        if guest is None:
            error = (
                f"No account uses {email}: an administrator creates it, "
                "under Administration > Users."
            )
            return await settings_page(
                db, user, sidebar, project, "sharing",
                guest_error=error, status_code=400,
            )  # fmt: skip
        if not await access.may(guest, Permission.READ, project):
            await members.add_guest(project, guest, by=user)
        return Redirect(path=settings_url(project, "sharing") + "#access")

    @post("/{project_id:uuid}/guests/{guest_id:uuid}/delete")
    @inject
    async def remove_guest(
        self,
        guest_id: FromPath[UUID],
        user: FromDishka[User],
        project: FromDishka[Project],
        members: FromDishka[Members],
        db: FromDishka[AsyncSession],
    ) -> Redirect:
        """Take back someone's access to the report."""
        guest = await db.get(User, guest_id)
        if guest is None:
            raise NotFoundException(detail="No such account")
        await members.remove_guest(project, guest, by=user)
        return Redirect(path=settings_url(project, "sharing") + "#access")

    @post("/{project_id:uuid}/share/{link_id:uuid}/delete")
    @inject
    async def unshare(
        self,
        link_id: FromPath[UUID],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
    ) -> Redirect:
        """Revoke a link: whoever has it sees nothing from now on."""
        await db.execute(
            delete(ShareLink).where(
                ShareLink.id == link_id, ShareLink.project_id == project.id
            )
        )
        return Redirect(path=settings_url(project, "sharing") + "#sharing")

    @post("/{project_id:uuid}/recipients/")
    @inject
    async def add_recipient(
        self,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
        data: Annotated[RecipientForm, FormBody],
    ) -> Redirect | Template:
        """Send the project's email report to an address without an
        account. Its first goes on the next Monday, or 1st: the day it is
        asked for counts as sent. An address that gets it already changes
        frequency."""
        try:
            email = parse_email(data.email)
            frequency = Frequency(data.frequency)
        except ValueError:
            return await settings_page(
                db, user, sidebar, project, "sharing",
                recipient_error="An email address, and daily, weekly or monthly.",
                status_code=400,
            )  # fmt: skip
        recipients = list(
            await db.scalars(
                select(ReportRecipient).where(ReportRecipient.project_id == project.id)
            )
        )
        found = next((r for r in recipients if r.email == email), None)
        if found is not None:
            found.frequency = frequency
        elif len(recipients) >= MAX_RECIPIENTS:
            return await settings_page(
                db, user, sidebar, project, "sharing",
                recipient_error=f"A report goes to {MAX_RECIPIENTS} addresses at most.",
                status_code=400,
            )  # fmt: skip
        else:
            people = await editors(db, [project.organization_id])
            tz = first_timezone(people[project.organization_id])
            db.add(
                ReportRecipient(
                    project_id=project.id,
                    email=email,
                    frequency=frequency,
                    last_sent_on=utcnow().astimezone(tz).date(),
                    token=secrets.token_urlsafe(24),
                )
            )
        return Redirect(path=settings_url(project, "sharing") + "#reports")

    @post("/{project_id:uuid}/recipients/{recipient_id:uuid}/delete")
    @inject
    async def remove_recipient(
        self,
        recipient_id: FromPath[UUID],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
    ) -> Redirect:
        """Stop sending the report to an address."""
        await db.execute(
            delete(ReportRecipient).where(
                ReportRecipient.id == recipient_id,
                ReportRecipient.project_id == project.id,
            )
        )
        return Redirect(path=settings_url(project, "sharing") + "#reports")

    @post("/{project_id:uuid}/public/")
    @inject
    async def publish(
        self, project: FromDishka[Project], db: FromDishka[AsyncSession]
    ) -> Redirect:
        """Open the project's public pages (web.routes.public), at a new
        address: one turned off and on again leaves the old one dead."""
        project.public_key = secrets.token_urlsafe(12)
        return Redirect(path=settings_url(project, "sharing") + "#public")

    @post("/{project_id:uuid}/public/delete")
    @inject
    async def unpublish(self, project: FromDishka[Project]) -> Redirect:
        """Close the public pages: their badges go blank wherever shown."""
        project.public_key = ""
        return Redirect(path=settings_url(project, "sharing") + "#public")
