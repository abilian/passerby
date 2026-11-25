"""Share links: a project's report for someone without an account."""

from __future__ import annotations

from uuid import UUID

from advanced_alchemy.base import UUIDAuditBase
from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column


class ShareLink(UUIDAuditBase):
    """A secret link to a project's report, for someone without an account.
    Anyone holding the link sees the report, read-only; deleting the link
    revokes it. The token is kept as it is, so that the link can be copied
    again: it opens aggregate figures of one project, nothing more."""

    project_id: Mapped[UUID] = mapped_column(ForeignKey("project.id"), index=True)
    token: Mapped[str] = mapped_column(String(64), unique=True)
    # Who it is for, as whoever made it says: "the client", "the board".
    label: Mapped[str] = mapped_column(default="")
    # The sites whose pages may frame the link's pages, as the
    # Content-Security-Policy's frame-ancestors reads them: origins,
    # space-separated. Empty, no page may.
    embed_on: Mapped[str] = mapped_column(default="", server_default="")
