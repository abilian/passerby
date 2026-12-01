"""What the app remembers of what it sends: the problems already sent, on
each channel, and who gets an email report of which project."""

from __future__ import annotations

import enum
from datetime import date
from uuid import UUID

from advanced_alchemy.base import UUIDAuditBase
from sqlalchemy import ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from passerby.db import string_enum


class Channel(enum.StrEnum):
    """Where a project's alerts go."""

    WEBHOOK = "webhook"  # Project.webhook_url
    EMAIL = "email"  # the owner's address, when Project.email_alerts


class PostedAlert(UUIDAuditBase):
    """A project's problem (`attention.Problem.kind`) sent on a channel.
    Deleted when the problem goes: one that comes back is sent again."""

    __table_args__ = (UniqueConstraint("project_id", "kind", "channel"),)

    project_id: Mapped[UUID] = mapped_column(ForeignKey("project.id"), index=True)
    kind: Mapped[str] = mapped_column(String(20))
    channel: Mapped[Channel] = mapped_column(
        string_enum(Channel), default=Channel.WEBHOOK, server_default="webhook"
    )


class Frequency(enum.StrEnum):
    WEEKLY = "weekly"  # on Mondays, the 7 days before
    MONTHLY = "monthly"  # on the 1st, the month before


class ReportSubscription(UUIDAuditBase):
    """A user's email report of a project they can read."""

    __table_args__ = (UniqueConstraint("user_id", "project_id"),)

    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id"), index=True)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("project.id"), index=True)
    frequency: Mapped[Frequency] = mapped_column(string_enum(Frequency))
    # The user's local day the last report went out (or the subscription
    # began): the next is due on the first Monday, or 1st, after it.
    last_sent_on: Mapped[date]
