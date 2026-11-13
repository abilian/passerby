"""Why visits are left out, and the lists the administrators add to."""

from __future__ import annotations

import enum

from advanced_alchemy.base import UUIDAuditBase
from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column


class ExcludedReason(enum.StrEnum):
    """Why a visit is left out of the reports. Kept for inspection."""

    BOT_UA = "bot-ua"
    HEADLESS = "headless"
    DATACENTER = "datacenter"
    COUNTRY = "country"
    REFERRER_SPAM = "referrer-spam"


class HostingNetwork(UUIDAuditBase):
    """A hosting network the shipped list misses, added by the instance's
    administrators: its visits are left out of every project's reports."""

    asn: Mapped[int] = mapped_column(unique=True)
    org: Mapped[str] = mapped_column(default="")  # its name, for the lists


class BlockedCountry(UUIDAuditBase):
    """A country whose visits every project leaves out, set by the instance's
    administrators (a project blocks others in its own settings)."""

    code: Mapped[str] = mapped_column(String(2), unique=True)  # ISO 3166 alpha-2


class SpamReferrer(UUIDAuditBase):
    """A referrer-spam domain the shipped list misses, added by the
    instance's administrators: visits it refers, from it or a subdomain,
    are left out of every project's reports."""

    domain: Mapped[str] = mapped_column(String(255), unique=True)
