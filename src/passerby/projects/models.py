"""Projects group sites, identified by hostname, under shared settings."""

from __future__ import annotations

import enum
import ipaddress
import re
from datetime import datetime
from fnmatch import fnmatchcase
from typing import TYPE_CHECKING
from urllib.parse import urlsplit
from uuid import UUID

from advanced_alchemy.base import UUIDAuditBase
from neozen.storage.sqlalchemy.models import Organization
from sqlalchemy import ForeignKey, LargeBinary, String, UniqueConstraint, false
from sqlalchemy.orm import Mapped, mapped_column, relationship

from passerby.db import string_enum, utcnow

if TYPE_CHECKING:
    from ipaddress import IPv4Network, IPv6Network


# One DNS label: letters, digits, hyphens, not at either end.
_LABEL = r"(?!-)[a-z0-9-]{1,63}(?<!-)"
_HOSTNAME = re.compile(rf"^{_LABEL}(\.{_LABEL})*$")


class StatusEnum(enum.Enum):
    ACTIVE = "AC"
    ARCHIVED = "AR"


def normalize_hostname(host: str) -> str:
    """Lower-case, drop a port and a leading `www.`."""
    host = host.strip().lower().rstrip(".")
    if host.startswith("["):  # IPv6 literal, possibly with a port
        return host[1 : host.find("]")]
    if host.count(":") > 1:  # IPv6 literal unbracketed, as urlsplit gives it
        return host
    host = host.split(":", maxsplit=1)[0]
    return host.removeprefix("www.")


def is_trackable_hostname(host: str) -> bool:
    """False for IP literals and local names, which never belong to a site."""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return False
    if host == "localhost" or host.endswith((".localhost", ".local")):
        return False
    return bool(_HOSTNAME.match(host))


def host_of(url: str) -> str:
    """An address's hostname; empty when it has none, or isn't one."""
    try:
        return urlsplit(url).hostname or ""
    except ValueError:  # e.g. "http://[x": an IPv6 bracket left open
        return ""


def referrer_host(host: str, site_hostname: str) -> str:
    """A referrer's host as kept, and as the rules judge it: normalised, and
    empty for navigation within the site itself."""
    host = normalize_hostname(host)
    return "" if host == site_hostname else host


def candidate_patterns(host: str) -> list[str]:
    """Patterns that could match `host`, most specific first.

    `a.b.example.com` → `a.b.example.com`, `*.b.example.com`,
    `*.example.com`, `*.com`.
    """
    labels = host.split(".")
    return [host] + ["*." + ".".join(labels[i:]) for i in range(1, len(labels))]


def parse_pattern(pattern: str) -> str:
    """Normalize a host pattern, or raise ValueError if it isn't one.

    A pattern is an exact hostname (`example.com`, also matching
    `www.example.com`) or a wildcard over subdomains (`*.example.com`,
    which does not match `example.com` itself).
    """
    pattern = pattern.strip().lower().rstrip(".")
    host = pattern.removeprefix("*.")
    if host != pattern:
        valid = "." in host and bool(_HOSTNAME.match(host))
    else:
        pattern = host = host.removeprefix("www.")
        valid = bool(_HOSTNAME.match(host))
    if not valid:
        msg = f"Not a hostname or *.domain pattern: {pattern!r}"
        raise ValueError(msg)
    return pattern


def patterns_overlap(a: str, b: str) -> bool:
    """Whether some hostname matches both patterns (parse_pattern's): the
    same, or one a wildcard over the other's domain."""

    def covers(wildcard: str, other: str) -> bool:
        return wildcard.startswith("*.") and other.endswith(wildcard[1:])

    return a == b or covers(a, b) or covers(b, a)


def parse_network_list(networks: str) -> list[IPv4Network | IPv6Network]:
    """Parse a comma-separated list of CIDR networks."""
    if len(networks.strip()) == 0:
        return []
    return [ipaddress.ip_network(network.strip()) for network in networks.split(",")]


class Project(UUIDAuditBase):
    name: Mapped[str]
    # The organization it belongs to, NeoZen's: the roles there open it
    # (passerby.organizations).
    organization_id: Mapped[str] = mapped_column(
        ForeignKey(Organization.id), index=True
    )
    status: Mapped[StatusEnum] = mapped_column(
        string_enum(StatusEnum), default=StatusEnum.ACTIVE
    )

    respect_dnt: Mapped[bool] = mapped_column(default=True)
    # Collect and show only what the CNIL's consent exemption allows: no
    # campaign parameters or referrer paths, no visit log, no figure under
    # MIN_VISITS visits. Ticked on the creation form; off for projects made
    # before it existed, which keep what they had.
    consent_exempt: Mapped[bool] = mapped_column(default=False, server_default=false())
    # Comma-separated CIDR networks whose traffic is dropped (our own offices).
    ignored_ips: Mapped[str] = mapped_column(default="")
    # Comma-separated paths whose hits are dropped, `*` matching anything:
    # `/preview/*`.
    ignored_paths: Mapped[str] = mapped_column(default="", server_default="")
    # Comma-separated ISO 3166-1 alpha-2 codes whose traffic is tagged.
    blocked_countries: Mapped[str] = mapped_column(default="")
    # Comma-separated AS numbers of hosting networks whose traffic is tagged,
    # on top of the instance's list.
    excluded_asns: Mapped[str] = mapped_column(default="", server_default="")
    # Visits older than this many days are deleted; None keeps everything.
    retention_days: Mapped[int | None] = mapped_column(default=None)
    # Where alerts are posted (Slack, Mattermost, any URL taking JSON); none
    # without. The last failure to post, kept until a post succeeds.
    webhook_url: Mapped[str] = mapped_column(String(500), default="", server_default="")
    webhook_error: Mapped[str] = mapped_column(
        String(300), default="", server_default=""
    )
    webhook_failed_at: Mapped[datetime | None] = mapped_column(default=None)
    # What the public pages' addresses carry: the status page, the badges
    # and widgets (web.routes.public); empty, there are none. Public: it
    # opens aggregate figures and the watched sites' uptime, nothing more.
    public_key: Mapped[str] = mapped_column(String(32), default="", server_default="")
    # What signs the posts (passerby.alerts.send.signature): a new one with
    # each new address, none without.
    webhook_secret: Mapped[str] = mapped_column(
        String(64), default="", server_default=""
    )
    # The owners and editors get the alerts by email too, when the instance
    # sends mail.
    email_alerts: Mapped[bool] = mapped_column(default=False, server_default=false())

    # The project's icon in menus and lists: its site's favicon, fetched by the
    # server, or an uploaded image (which a fetch doesn't replace).
    # The bytes load only when asked for: every page lists the projects.
    icon: Mapped[bytes | None] = mapped_column(LargeBinary, default=None, deferred=True)
    icon_type: Mapped[str] = mapped_column(String(32), default="", server_default="")
    # A digest of the bytes: the icon's URL changes when it does, so browsers
    # can keep it for good.
    icon_version: Mapped[str] = mapped_column(String(16), default="", server_default="")
    icon_uploaded: Mapped[bool] = mapped_column(default=False, server_default="0")

    host_patterns: Mapped[list[HostPattern]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
        order_by="HostPattern.pattern",
        lazy="selectin",
    )

    @property
    def is_active(self) -> bool:
        return self.status == StatusEnum.ACTIVE

    def get_ignored_networks(self) -> list[IPv4Network | IPv6Network]:
        return parse_network_list(self.ignored_ips)

    def ignores_path(self, path: str) -> bool:
        return any(
            fnmatchcase(path, p.strip()) for p in self.ignored_paths.split(",") if p
        )

    def get_blocked_countries(self) -> set[str]:
        return {
            c.strip().upper() for c in self.blocked_countries.split(",") if c.strip()
        }

    def get_excluded_asns(self) -> set[int]:
        return {int(a) for a in self.excluded_asns.split(",") if a.strip()}

    def __repr__(self) -> str:
        return f"<Project {self.name}>"


class HostPattern(UUIDAuditBase):
    """Claims a hostname, or all subdomains of a domain, for a project."""

    project_id: Mapped[UUID] = mapped_column(ForeignKey("project.id"), index=True)
    pattern: Mapped[str] = mapped_column(String(255), unique=True)

    project: Mapped[Project] = relationship(back_populates="host_patterns")


class Site(UUIDAuditBase):
    """A hostname seen under a project, created on its first hit. Archived,
    its hits aren't recorded; its history stays in the project's reports.
    A hostname whose pattern moves to another project gets a site there: the
    first keeps its history, its settings and its monitoring."""

    __table_args__ = (UniqueConstraint("project_id", "hostname"),)

    project_id: Mapped[UUID] = mapped_column(ForeignKey("project.id"), index=True)
    hostname: Mapped[str] = mapped_column(String(255))
    archived_at: Mapped[datetime | None] = mapped_column(default=None)
    # The last page seen showing the opt-out switch, and when.
    optout_path: Mapped[str | None] = mapped_column(default=None)
    optout_seen_at: Mapped[datetime | None] = mapped_column(default=None)
    # The address the worker checks to know whether the site answers; empty
    # when the site isn't watched (passerby.liveness).
    liveness_url: Mapped[str] = mapped_column(
        String(500), default="", server_default=""
    )
    # When its domain name expires, as its registry last said (RDAP); None
    # until asked, or when the registry doesn't say (passerby.liveness.domains).
    domain_expires_at: Mapped[datetime | None] = mapped_column(default=None)


class UnclaimedHost(UUIDAuditBase):
    """A hostname that sent hits but matches no project. No visit data."""

    hostname: Mapped[str] = mapped_column(String(255), unique=True)
    hits: Mapped[int] = mapped_column(default=0)
    first_seen_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(default=utcnow)


class ProjectStar(UUIDAuditBase):
    """A project a user starred: it comes first on their overview."""

    __table_args__ = (UniqueConstraint("user_id", "project_id"),)

    user_id: Mapped[UUID] = mapped_column(ForeignKey("user.id"), index=True)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("project.id"), index=True)


MAX_LABEL = 50


class ProjectLabel(UUIDAuditBase):
    """A name its editors sort projects by: the overview shows a label's
    projects alone. Names that differ by case only are one label (the
    settings keep the spelling in use)."""

    __table_args__ = (UniqueConstraint("project_id", "name"),)

    project_id: Mapped[UUID] = mapped_column(ForeignKey("project.id"), index=True)
    name: Mapped[str] = mapped_column(String(MAX_LABEL))
