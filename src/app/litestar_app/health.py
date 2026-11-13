"""The instance's health, for its administrators: is every moving part
working? Each check reads one thing and says how it is, in plain words."""

from __future__ import annotations

import importlib.metadata
import platform
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Literal

from sqlalchemy import func, select

from app.litestar_app.retention import UNCLAIMED_HOST_RETENTION
from app.litestar_app.rules import (
    CRAWLER_MARKERS,
    HOSTING_ASNS,
    SPAM_DOMAINS,
    InstanceRules,
    instance_rules,
)
from app.litestar_app.ui import num, when
from app.models import (
    DailySalt,
    Event,
    Project,
    UnclaimedHost,
    Visit,
)
from app.schema import schema_is_current

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.orm import InstrumentedAttribute
    from sqlalchemy.sql import ColumnElement

    from app.litestar_app.config import Settings
    from app.litestar_app.services.geoip import GeoIP, Kind

Tone = Literal["success", "warning", "danger", "neutral"]

# DB-IP publishes its databases monthly; past six weeks, updates stopped.
GEOIP_STALE = timedelta(days=45)
# No hit for this long, on an instance that has projects: collection stopped.
QUIET = timedelta(days=1)
# Housekeeping runs with the day's first hit; this much slack before worrying.
HOUSEKEEPING_SLACK = timedelta(days=2)


@dataclass(frozen=True)
class Check:
    name: str
    tone: Tone
    summary: str
    detail: str = ""


def geoip_check(kind: Kind, built: datetime | None, now: datetime) -> Check:
    name = {"country": "GeoIP countries", "asn": "GeoIP networks"}[kind]
    if built is None:
        consequence = {
            "country": "Visits have no country, and blocked countries can't be "
            "enforced.",
            "asn": "Visits have no network, and hosting networks aren't filtered.",
        }[kind]
        return Check(
            name,
            "danger",
            "No database",
            f"{consequence} Run abilian-analytics geoip update.",
        )
    age = now - built
    if age > GEOIP_STALE:
        return Check(
            name,
            "warning",
            f"Built {age.days} days ago",
            "Updates have stopped: is the geoip worker (abilian-analytics geoip "
            "keep-updated) running?",
        )
    return Check(name, "success", f"Built {age.days} days ago", "From DB-IP Lite.")


def salt_check(oldest_salt_day: date | None, today: date) -> Check:
    """Salts older than yesterday's should be gone: kept, they let a day's
    visitor hashes be recomputed from an address and a browser."""
    name = "Daily salts"
    if oldest_salt_day is None or (today - oldest_salt_day).days <= 1:
        return Check(name, "success", "None older than yesterday")
    days = (today - oldest_salt_day).days
    return Check(
        name,
        "danger",
        f"One is {days} days old",
        "The daily housekeeping isn't running: old salts make visitor hashes "
        "recomputable. It runs with the day's first hit.",
    )


def retention_check(
    oldest_excluded: datetime | None,
    oldest_unclaimed: datetime | None,
    excluded_days: int,
    now: datetime,
) -> Check:
    name = "Retention"
    late = []
    if (
        oldest_excluded
        and now - oldest_excluded > timedelta(days=excluded_days) + HOUSEKEEPING_SLACK
    ):
        late.append(f"visits left out, from {when(oldest_excluded, 'UTC')}")
    if (
        oldest_unclaimed
        and now - oldest_unclaimed > UNCLAIMED_HOST_RETENTION + HOUSEKEEPING_SLACK
    ):
        late.append(f"unclaimed hostnames, from {when(oldest_unclaimed, 'UTC')}")
    if late:
        return Check(
            name,
            "warning",
            "Expired data is still here",
            "Not purged: " + "; ".join(late) + ". The purge runs with the day's "
            "first hit, or with the command abilian-analytics purge.",
        )
    return Check(
        name,
        "success",
        f"Visits left out kept {excluded_days} days",
        "Each project sets how long it keeps its own visits.",
    )


def collection_check(last_hit: datetime | None, projects: int, now: datetime) -> Check:
    name = "Collection"
    if last_hit is None:
        tone: Tone = "warning" if projects else "neutral"
        return Check(name, tone, "No hit received yet")
    if now - last_hit > QUIET and projects:
        return Check(
            name,
            "warning",
            f"Last hit {when(last_hit, 'UTC')} (UTC)",
            "No hit for more than a day: is the tracker reachable?",
        )
    return Check(name, "success", f"Last hit {when(last_hit, 'UTC')} (UTC)")


def rules_check(rules: InstanceRules) -> Check:
    """The shipped lists, and what the administrators added to them."""

    def added(count: int) -> str:
        return f" (and {num(count)} added here)" if count else ""

    networks = added(len(rules.hosting - HOSTING_ASNS))
    domains = added(len(rules.spam_domains - SPAM_DOMAINS))
    countries = (
        f" {num(len(rules.countries))} countries blocked for every project."
        if rules.countries
        else ""
    )
    return Check(
        "Filtering lists",
        "neutral",
        f"{num(len(HOSTING_ASNS))} hosting networks{networks}, "
        f"{num(len(CRAWLER_MARKERS))} bot signatures, "
        f"{num(len(SPAM_DOMAINS))} spam domains{domains}",
        "Shipped with the application; they change with its upgrades. "
        "Administrators add to them under Filtering rules." + countries,
    )


async def instance_checks(
    db: AsyncSession, settings: Settings, geoip: GeoIP, now: datetime
) -> list[Check]:
    """Every check, the most important first."""

    async def oldest[T](
        column: InstrumentedAttribute[T], *where: ColumnElement[bool]
    ) -> T | None:
        return await db.scalar(select(func.min(column)).where(*where))

    connection = await db.connection()
    current = await connection.run_sync(schema_is_current)
    projects = await db.scalar(select(func.count(Project.id)))
    return [
        collection_check(
            await db.scalar(select(func.max(Event.last_seen_at))), projects or 0, now
        ),
        geoip_check("country", geoip.built("country"), now),
        geoip_check("asn", geoip.built("asn"), now),
        salt_check(await oldest(DailySalt.day), now.date()),
        retention_check(
            await oldest(Visit.started_at, Visit.excluded_reason.is_not(None)),
            await oldest(UnclaimedHost.last_seen_at),
            settings.excluded_retention_days,
            now,
        ),
        Check(
            "Database schema",
            "success" if current else "danger",
            "Up to date" if current else "Migrations to apply",
            "" if current else "Run alembic upgrade head (Hop3 does on release).",
        ),
        rules_check(await instance_rules(db)),
    ]


async def instance_facts(db: AsyncSession) -> list[tuple[str, str]]:
    """What the instance holds and runs on."""
    counts = {}
    for label, model in (
        ("Projects", Project),
        ("Visits", Visit),
        ("Page views and events", Event),
        ("Unclaimed hostnames", UnclaimedHost),
    ):
        counts[label] = num(await db.scalar(select(func.count(model.id))) or 0)
    return [
        ("Version", importlib.metadata.version("abilian-analytics")),
        ("Python", platform.python_version()),
        ("Database", db.get_bind().dialect.name),
        *counts.items(),
    ]
