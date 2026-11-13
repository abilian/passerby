"""What the reports remember of their readers: the problems they dismissed."""

from __future__ import annotations

from uuid import UUID

from advanced_alchemy.base import UUIDAuditBase
from sqlalchemy import ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column


class Dismissal(UUIDAuditBase):
    """A problem of the overview's "Needs attention" a user dismissed, for a
    while (see `attention.DISMISS_FOR`). The key names the problem: a
    project's id and the problem's kind, or an unclaimed hostname."""

    __table_args__ = (UniqueConstraint("user_id", "key"),)

    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id"), index=True)
    key: Mapped[str] = mapped_column(String(300))
