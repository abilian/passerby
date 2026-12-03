"""Visits and the events (page views) inside them."""

from __future__ import annotations

import enum
from datetime import date, datetime, timedelta
from typing import Any
from urllib.parse import parse_qsl, urlencode
from uuid import UUID

from advanced_alchemy.base import UUIDAuditBase
from sqlalchemy import ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from passerby.db import string_enum, utcnow
from passerby.filtering.models import ExcludedReason


class DeviceType(enum.StrEnum):
    """What a visit was made with, from its user agent (or Umami's guess)."""

    ROBOT = "ROBOT"
    PHONE = "PHONE"
    TABLET = "TABLET"
    DESKTOP = "DESKTOP"
    OTHER = "OTHER"


class Source(enum.StrEnum):
    """Where a visit was recorded: by our tracker, or imported."""

    NATIVE = "native"
    UMAMI = "umami"
    MATOMO = "matomo"
    CSV = "csv"


class EventType(enum.StrEnum):
    PAGEVIEW = "pageview"
    CUSTOM = "custom"


EXCLUDED = "excluded_reason IS NOT NULL"


class Visit(UUIDAuditBase):
    """One visit to a project: consecutive events from one visitor.

    A visit spans the project's sites. It ends after a period of
    inactivity, and at midnight UTC, when the visitor hash's salt changes.
    """

    __table_args__ = (
        Index("ix_visit_lookup", "project_id", "visitor_hash", "last_seen_at"),
        Index("ix_visit_project_started", "project_id", "started_at"),
        Index("ix_visit_project_last_seen", "project_id", "last_seen_at"),
        # The excluded visits only, for their purge and the health page.
        Index(
            "ix_visit_excluded_started",
            "started_at",
            postgresql_where=text(EXCLUDED),
            sqlite_where=text(EXCLUDED),
        ),
    )

    project_id: Mapped[UUID] = mapped_column(ForeignKey("project.id"))
    visitor_hash: Mapped[str] = mapped_column(String(64))
    started_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(default=utcnow)

    browser: Mapped[str] = mapped_column(default="")
    os: Mapped[str] = mapped_column(default="")
    # Major versions only ("131", "15"): empty when the user agent has none.
    browser_version: Mapped[str] = mapped_column(
        String(8), default="", server_default=""
    )
    os_version: Mapped[str] = mapped_column(String(8), default="", server_default="")
    # From the tracker: the screen's width as a class (ingest.SCREEN_CLASSES),
    # never the width itself, and the browser's language as its first subtag.
    # Empty for the pixel, imports, and visits from before 0.5.
    screen: Mapped[str] = mapped_column(String(7), default="", server_default="")
    language: Mapped[str] = mapped_column(String(3), default="", server_default="")
    device_type: Mapped[DeviceType] = mapped_column(
        string_enum(DeviceType, length=7), default=DeviceType.OTHER
    )
    country: Mapped[str] = mapped_column(String(2), default="")
    asn: Mapped[int | None] = mapped_column(default=None)
    asn_org: Mapped[str] = mapped_column(default="")

    is_bounce: Mapped[bool] = mapped_column(default=True)
    # The visit's first and last page views (custom events aside), kept as
    # they arrive: the entry pages, exit pages and campaigns count these.
    # None until the visit has a page view.
    entry_path: Mapped[str | None] = mapped_column(default=None)
    entry_query: Mapped[str] = mapped_column(default="", server_default="")
    exit_path: Mapped[str | None] = mapped_column(default=None)
    excluded_reason: Mapped[ExcludedReason | None] = mapped_column(
        string_enum(ExcludedReason), default=None
    )
    source: Mapped[Source] = mapped_column(string_enum(Source), default=Source.NATIVE)

    @property
    def duration(self) -> timedelta:
        return self.last_seen_at - self.started_at

    def __repr__(self) -> str:
        return f"<Visit {str(self.id)[:8]}>"


# The standard UTM parameters. Tools add their own `utm_` ones, such as a
# per-recipient id in a mailing's links: those aren't kept.
UTM_PARAMETERS = frozenset(
    ("utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content")
)


def campaign_query(query: str) -> str:
    """The part of a page's query string that is kept: the UTM parameters,
    which the campaign report reads. The rest can carry personal data (an
    email, a reset token, a search), which isn't ours to keep."""
    pairs = parse_qsl(query, keep_blank_values=True)
    return urlencode([(key, value) for key, value in pairs if key in UTM_PARAMETERS])


def without_query(url: str) -> str:
    """A referrer as it is kept: without its query string, for the same
    reason."""
    return url.split("?", 1)[0].split("#", 1)[0]


class Event(UUIDAuditBase):
    """A page view (or, later, a custom event) within a visit."""

    __table_args__ = (
        Index("ix_event_project_occurred", "project_id", "occurred_at"),
        Index("ix_event_site_occurred", "site_id", "occurred_at"),
        Index("ix_event_visit_client", "visit_id", "client_id"),
    )

    visit_id: Mapped[UUID] = mapped_column(ForeignKey("visit.id"))
    # Denormalized from the visit, so reports filter events without a join.
    project_id: Mapped[UUID] = mapped_column(ForeignKey("project.id"))
    site_id: Mapped[UUID] = mapped_column(ForeignKey("site.id"))
    # Generated by the tracker per page view; heartbeats repeat it.
    client_id: Mapped[str] = mapped_column(String(64), default="")
    # Copied from the visit (excluded_reason is not None), so reports can
    # filter events without joining visits. Whatever changes a visit's
    # exclusion must update its events too.
    excluded: Mapped[bool] = mapped_column(default=False, server_default="0")

    type: Mapped[EventType] = mapped_column(
        string_enum(EventType), default=EventType.PAGEVIEW
    )
    occurred_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(default=utcnow)

    path: Mapped[str] = mapped_column(default="/")
    # Only the UTM parameters (`campaign_query`).
    query: Mapped[str] = mapped_column(default="")
    # Without its query string (`without_query`).
    referrer: Mapped[str] = mapped_column(default="")
    # The referrer's hostname, without `www.`; empty when there is none.
    referrer_host: Mapped[str] = mapped_column(
        String(255), default="", server_default=""
    )
    load_time: Mapped[float | None] = mapped_column(default=None)
    # Sent with the heartbeats, the latest kept: how far down the page was
    # read (a percentage, the deepest), and the Core Web Vitals (LCP and INP
    # in milliseconds, CLS unitless). None when the browser measured nothing.
    scroll: Mapped[int | None] = mapped_column(default=None)
    lcp_ms: Mapped[float | None] = mapped_column(default=None)
    inp_ms: Mapped[float | None] = mapped_column(default=None)
    cls: Mapped[float | None] = mapped_column(default=None)
    # The page said it was a "not found" page (`data-404`, or notFound()).
    not_found: Mapped[bool] = mapped_column(default=False, server_default="0")

    name: Mapped[str] = mapped_column(default="")
    properties: Mapped[dict[str, Any]] = mapped_column(default=dict)
    source: Mapped[Source] = mapped_column(string_enum(Source), default=Source.NATIVE)


class DailySalt(UUIDAuditBase):
    """The random salt of visitor hashes for one UTC day.

    Deleted after two days: once it's gone, that day's hashes can't be
    recomputed from an IP and a user agent.
    """

    day: Mapped[date] = mapped_column(unique=True)
    value: Mapped[str] = mapped_column(String(64))
