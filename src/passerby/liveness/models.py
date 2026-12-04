"""What the liveness checks record: each check, and the incidents."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from advanced_alchemy.base import UUIDAuditBase
from sqlalchemy import ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

# The longest reason kept for a failure ("503", "timed out", a TLS error…).
MAX_REASON = 200


class LivenessCheck(UUIDAuditBase):
    """One request to a watched site, and what came back. Kept CHECKS_KEPT."""

    __table_args__ = (
        # A site's checks, and its latest (`latest_check`) at a glance: a
        # site checked every 5 minutes has 8,640 of them.
        Index("ix_liveness_check_site_checked", "site_id", "checked_at"),
    )

    site_id: Mapped[UUID] = mapped_column(ForeignKey("site.id"))
    checked_at: Mapped[datetime] = mapped_column(index=True)
    ok: Mapped[bool]
    status: Mapped[int | None] = mapped_column(default=None)  # None: no answer
    response_ms: Mapped[int | None] = mapped_column(default=None)
    reason: Mapped[str] = mapped_column(String(MAX_REASON), default="")
    # When the site's TLS certificate expires; None over http, or unreadable.
    cert_expires_at: Mapped[datetime | None] = mapped_column(default=None)


class Incident(UUIDAuditBase):
    """A site down: opened by two failed checks in a row, from the first
    one; closed by the first success, or when the site is no longer checked.
    Kept for good."""

    site_id: Mapped[UUID] = mapped_column(ForeignKey("site.id"), index=True)
    started_at: Mapped[datetime]
    ended_at: Mapped[datetime | None] = mapped_column(default=None, index=True)
    reason: Mapped[str] = mapped_column(String(MAX_REASON))
    # The reminders sent that the site is still down (checks.REMINDERS).
    reminders: Mapped[int] = mapped_column(default=0, server_default="0")
