"""Who else may read a project's report: share links and viewers."""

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

from app.accounts.models import User, normalize_email, user_with_email
from app.projects.models import (
    Project,  # noqa: TC001 - Dishka
)
from app.sharing.models import ProjectViewer, ShareLink
from app.web.auth.guards import (
    auth_guard,
)
from app.web.forms import (
    FormBody,
    FormError,
    parse_origins,
)
from app.web.routes.projects import settings_page, settings_url
from app.web.ui import Sidebar  # noqa: TC001 - Dishka


@dataclass
class ShareForm:
    label: str = ""


@dataclass
class EmbedForm:
    sites: str = ""


@dataclass
class ViewerForm:
    email: str = ""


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
        try:
            link.embed_on = parse_origins(data.sites)
        except FormError as e:
            return await settings_page(
                db, user, sidebar, project, "sharing",
                embed_error=str(e), embed_link=str(link.id), status_code=400,
            )  # fmt: skip
        return Redirect(path=settings_url(project, "sharing") + f"#link-{link.id}")

    @post("/{project_id:uuid}/viewers/")
    @inject
    async def add_viewer(
        self,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
        data: Annotated[ViewerForm, FormBody],
    ) -> Redirect | Template:
        """Let someone with an account read the project's report."""
        settings = settings_url(project, "sharing")
        email = normalize_email(data.email)
        viewer = await db.scalar(user_with_email(email))
        if viewer is None:
            error = (
                f"No account uses {email}: an administrator creates it, "
                "under Administration > Users."
            )
            return await settings_page(
                db, user, sidebar, project, "sharing",
                viewer_error=error, status_code=400,
            )  # fmt: skip
        if viewer.id != user.id and not await db.scalar(
            select(ProjectViewer.id).where(
                ProjectViewer.project_id == project.id,
                ProjectViewer.user_id == viewer.id,
            )
        ):
            db.add(ProjectViewer(project_id=project.id, user_id=viewer.id))
        return Redirect(path=settings + "#access")

    @post("/{project_id:uuid}/viewers/{viewer_id:uuid}/delete")
    @inject
    async def remove_viewer(
        self,
        viewer_id: FromPath[UUID],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
    ) -> Redirect:
        """Take back someone's access to the report."""
        await db.execute(
            delete(ProjectViewer).where(
                ProjectViewer.id == viewer_id, ProjectViewer.project_id == project.id
            )
        )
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
