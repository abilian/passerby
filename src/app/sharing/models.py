"""Share links and viewers: who else may read a project's reports."""

from __future__ import annotations

from uuid import UUID

from advanced_alchemy.base import UUIDAuditBase
from sqlalchemy import ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column


class ShareLink(UUIDAuditBase):
    """A secret link to a project's report, for someone without an account.
    Anyone holding the link sees the report, read-only; deleting the link
    revokes it. The token is kept as it is, so the owner can copy the link
    again: it opens aggregate figures of one project, nothing more."""

    project_id: Mapped[UUID] = mapped_column(ForeignKey("project.id"), index=True)
    token: Mapped[str] = mapped_column(String(64), unique=True)
    # Who it is for, as the owner says: "the client", "the board".
    label: Mapped[str] = mapped_column(default="")
    # The sites whose pages may frame the link's pages, as the
    # Content-Security-Policy's frame-ancestors reads them: origins,
    # space-separated. Empty, no page may.
    embed_on: Mapped[str] = mapped_column(default="", server_default="")


class ProjectViewer(UUIDAuditBase):
    """A user who may read a project's report without owning the project:
    a client, a colleague. The owner adds and removes them."""

    __table_args__ = (UniqueConstraint("project_id", "user_id"),)

    project_id: Mapped[UUID] = mapped_column(ForeignKey("project.id"), index=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id"), index=True)
