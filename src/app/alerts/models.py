"""What the alerts remember: the problems already posted."""

from __future__ import annotations

from uuid import UUID

from advanced_alchemy.base import UUIDAuditBase
from sqlalchemy import ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column


class PostedAlert(UUIDAuditBase):
    """A project's problem (`attention.Problem.kind`) posted to its webhook.
    Deleted when the problem goes: one that comes back is posted again."""

    __table_args__ = (UniqueConstraint("project_id", "kind"),)

    project_id: Mapped[UUID] = mapped_column(ForeignKey("project.id"), index=True)
    kind: Mapped[str] = mapped_column(String(20))
