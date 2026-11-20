"""The instance's health, for its administrators: is every moving part
working? Each check reads one thing and says how it is, in plain words."""

from __future__ import annotations

import importlib.metadata
import platform
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Literal

from sqlalchemy import func, select

from app.db import schema_is_current
from app.filtering.rules import (
    CRAWLER_MARKERS,
    HOSTING_ASNS,
    SPAM_DOMAINS,
    InstanceRules,
    instance_rules,
)
from app.housekeeping.retention import UNCLAIMED_HOST_RETENTION
from app.liveness.checks import monitored_sites
from app.liveness.models import LivenessCheck
from app.projects.models import Project, Site, StatusEnum, UnclaimedHost
from app.text import num, when
from app.tracking.models import DailySalt, Event, Visit

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.orm import InstrumentedAttribute
    from sqlalchemy.sql import ColumnElement

    from app.config import Settings
    from app.tracking.geoip import GeoIP, Kind

Tone = Literal["success", "warning", "danger", "neutral"]

# DB-IP publishes its databases monthly; past six weeks, updates stopped.
GEOIP_STALE = timedelta(days=45)
# No hit for this long, on an instance that has projects: collection stopped.
QUIET = timedelta(days=1)
# Housekeeping runs with the day's first hit; this much slack before worrying.
HOUSEKEEPING_SLACK = timedelta(days=2)
# The jobs check monitored sites every 5 minutes; three turns missed and
# they have stopped.
CHECKS_STOPPED = timedelta(minutes=15)
# The CNIL's 25 months, in days: the longest a consent-exempt project keeps
# its visits.
EXEMPT_RETENTION_DAYS = 760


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
            "Updates have stopped: the app's logs say why (job geoip).",
        )
    return Check(name, "success", f"Built {age.days} days ago", "From DB-IP Lite.")


def monitoring_check(monitored: int, last: datetime | None, now: datetime) -> Check:
    """Whether the jobs check the monitored sites: they run in the app's own
    process, unless it was started without them (uvicorn alone)."""
    name = "Monitoring"
    if not monitored:
        return Check(name, "neutral", "No site monitored")
    sites = f"{num(monitored)} site{'s' if monitored > 1 else ''} monitored"
    if last is None:
        return Check(
            name,
            "warning",
            f"{sites}, none checked yet",
            "They are checked within 5 minutes. If this stays, the app runs "
            "without its jobs: start it with myxo serve layout.toml.",
        )
    if now - last > CHECKS_STOPPED:
        return Check(
            name,
            "danger",
            f"{sites}, last check {when(last, 'UTC')} (UTC)",
            "Checks have stopped, and so have alerts and email reports: the "
            "app's logs say why, or it runs without its jobs (start it with "
            "myxo serve layout.toml).",
        )
    return Check(name, "success", f"{sites}, last check {when(last, 'UTC')} (UTC)")


async def monitoring(db: AsyncSession, now: datetime) -> Check:
    monitored = await db.scalar(
        select(func.count()).select_from(monitored_sites().subquery())
    )
    last = await db.scalar(select(func.max(LivenessCheck.checked_at)))
    return monitoring_check(monitored or 0, last, now)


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


def exemption_checks(project: Project, sites: list[Site]) -> list[Check]:
    """Whether a project meets the conditions of the CNIL's exemption from
    consent that its settings decide: what each asks, and what is missing.
    Informative: nothing is blocked."""
    exempt = Check("Consent-exempt mode", "success", "On")
    if not project.consent_exempt:
        exempt = Check(
            "Consent-exempt mode",
            "warning",
            "Off",
            "Campaigns, full referrers, the visit log and figures about a few "
            "visits are outside the exemption. Turn it on under Privacy.",
        )

    live = [site for site in sites if site.archived_at is None]
    unseen = [site.hostname for site in live if site.optout_seen_at is None]
    optout = Check("Opt-out switch", "success", "Seen on every site")
    if not live:
        optout = Check("Opt-out switch", "neutral", "No site yet")
    elif unseen:
        optout = Check(
            "Opt-out switch",
            "warning",
            f"Not seen on {', '.join(unseen)}",
            "Visitors must be able to object: paste the privacy notice, which "
            "holds the switch, into each site's privacy page.",
        )

    days = project.retention_days
    retention = Check("Retention", "success", f"Visits kept {days} days")
    if days is None or days > EXEMPT_RETENTION_DAYS:
        retention = Check(
            "Retention",
            "warning",
            "Visits kept forever" if days is None else f"Visits kept {days} days",
            f"The CNIL asks for 25 months at most: keep visits for "
            f"{EXEMPT_RETENTION_DAYS} days or less.",
        )

    signals = Check("Do Not Track and GPC", "success", "Respected")
    if not project.respect_dnt:
        signals = Check(
            "Do Not Track and GPC",
            "warning",
            "Ignored",
            "Visitors whose browser can't keep the opt-out rely on them.",
        )
    return [exempt, optout, retention, signals]


async def exemption_check(db: AsyncSession) -> Check:
    """The active projects that meet every condition of the exemption
    their settings decide (exemption_checks), and those that don't."""
    projects = list(
        await db.scalars(
            select(Project)
            .where(Project.status == StatusEnum.ACTIVE)
            .order_by(Project.name)
        )
    )
    sites = list(await db.scalars(select(Site)))
    lacking = [
        project.name
        for project in projects
        if any(
            check.tone == "warning"
            for check in exemption_checks(
                project, [s for s in sites if s.project_id == project.id]
            )
        )
    ]
    name = "Consent exemption"
    if not projects:
        return Check(name, "neutral", "No active project")
    met = len(projects) - len(lacking)
    summary = f"{num(met)} of {num(len(projects))} projects meet its conditions"
    if lacking:
        return Check(
            name,
            "warning",
            summary,
            "Not yet: " + ", ".join(lacking) + ". Each project's settings say "
            "what is missing.",
        )
    return Check(name, "success", summary)


async def last_hit(db: AsyncSession) -> datetime | None:
    """Every hit sets its visit's last_seen_at: the newest of each project's
    newest visit, each found through ix_visit_project_last_seen, not by
    reading every event."""
    newest = (
        select(func.max(Visit.last_seen_at))
        .where(Visit.project_id == Project.id)
        .scalar_subquery()
    )
    return await db.scalar(select(func.max(newest)))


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
        collection_check(await last_hit(db), projects or 0, now),
        geoip_check("country", geoip.built("country"), now),
        geoip_check("asn", geoip.built("asn"), now),
        await monitoring(db, now),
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
        await exemption_check(db),
    ]


async def instance_facts(db: AsyncSession) -> list[tuple[str, str]]:
    """What the instance holds and runs on."""
    counted = (
        ("Projects", Project),
        ("Visits", Visit),
        ("Page views and events", Event),
        ("Unclaimed hostnames", UnclaimedHost),
    )
    row = (
        await db.execute(
            select(
                *(
                    select(func.count(model.id)).scalar_subquery()
                    for _, model in counted
                )
            )
        )
    ).one()
    counts = {label: num(n) for (label, _), n in zip(counted, row, strict=True)}
    return [
        ("Version", importlib.metadata.version("abilian-analytics")),
        ("Python", platform.python_version()),
        ("Database", db.get_bind().dialect.name),
        *counts.items(),
    ]
