"""What the reports remember: the goals and funnels projects count, their
saved segments, the notes on their charts, and the problems readers
dismissed."""

from __future__ import annotations

import enum
from datetime import datetime
from uuid import UUID

from advanced_alchemy.base import UUIDAuditBase
from sqlalchemy import JSON, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from passerby.db import string_enum

# A page goal is a path; ending with this, a prefix of paths (/docs/*).
PREFIX_MARK = "*"


class GoalKind(enum.StrEnum):
    PAGE = "page"  # visits that saw the page, or a page under the prefix
    EVENT = "event"  # visits that sent the custom event


class Goal(UUIDAuditBase):
    """What a project counts as a success: the visits that reached a page or
    sent an event. A definition, not data: changing it changes past reports
    too."""

    __table_args__ = (UniqueConstraint("project_id", "kind", "value"),)

    project_id: Mapped[UUID] = mapped_column(ForeignKey("project.id"), index=True)
    kind: Mapped[GoalKind] = mapped_column(string_enum(GoalKind))
    value: Mapped[str] = mapped_column(String(255))

    @property
    def filter(self) -> dict[str, str]:
        """The report's filter to the visits that reached it."""
        return {"page" if self.kind is GoalKind.PAGE else "event": self.value}


class Funnel(UUIDAuditBase):
    """Steps a project wants visits to take in order: each a page (or a
    prefix) or an event, as a goal is. A definition, as a goal is: changing
    it changes past reports too."""

    project_id: Mapped[UUID] = mapped_column(ForeignKey("project.id"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    # [[kind, value], …]: GoalKind values, 2 to 6 of them.
    steps: Mapped[list[list[str]]] = mapped_column(JSON)

    @property
    def goals(self) -> list[Goal]:
        """Its steps, as goals (unsaved): what a visit reaches."""
        return [Goal(kind=GoalKind(kind), value=value) for kind, value in self.steps]


class Segment(UUIDAuditBase):
    """A set of the report's filters, named: "Mobile visitors from France".
    Saved by the project's owner, offered to whoever reads the report."""

    project_id: Mapped[UUID] = mapped_column(ForeignKey("project.id"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    # By query parameter, as Filters.active() gives them.
    filters: Mapped[dict[str, str]] = mapped_column(JSON)


# The longest note on a chart.
MAX_NOTE = 200


class Annotation(UUIDAuditBase):
    """A dated note on a project's chart: a release, a campaign, an outage.
    About the site, not its visitors."""

    project_id: Mapped[UUID] = mapped_column(ForeignKey("project.id"), index=True)
    at: Mapped[datetime]
    text: Mapped[str] = mapped_column(String(MAX_NOTE))


class Dismissal(UUIDAuditBase):
    """A problem of the overview's "Needs attention" a user dismissed, for a
    while (see `attention.DISMISS_FOR`). The key names the problem: a
    project's id and the problem's kind, or an unclaimed hostname."""

    __table_args__ = (UniqueConstraint("user_id", "key"),)

    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id"), index=True)
    key: Mapped[str] = mapped_column(String(300))
