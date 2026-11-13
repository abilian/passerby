"""Who else may read a project's report: share links and viewers."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID  # noqa: TC003 - Litestar reads it at runtime

from dishka.integrations.litestar import FromDishka, inject
from litestar import Controller, post
from litestar.params import FromPath  # noqa: TC002 - Litestar reads it at runtime
from litestar.response import Redirect, Template
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: TC002 - Dishka

from app.accounts.models import User, normalize_email
from app.projects.models import (
    Project,  # noqa: TC001 - Dishka
)
from app.sharing.models import ProjectViewer, ShareLink
from app.web.auth.guards import (
    auth_guard,
)
from app.web.forms import (
    FormBody,
)
from app.web.routes.projects import project_form, settings_page
from app.web.ui import Sidebar  # noqa: TC001 - Dishka


@dataclass
class ShareForm:
    label: str = ""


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
        return Redirect(path=f"/projects/{project.id}/settings/#sharing")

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
        settings = f"/projects/{project.id}/settings/"
        email = normalize_email(data.email)
        viewer = await db.scalar(select(User).where(User.email == email))
        if viewer is None:
            error = (
                f"No account uses {email}: an administrator creates it, "
                "under Administration > Users."
            )
            return await settings_page(
                db, user, sidebar, project, project_form(project),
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
        return Redirect(path=f"/projects/{project.id}/settings/#access")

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
        return Redirect(path=f"/projects/{project.id}/settings/#sharing")
