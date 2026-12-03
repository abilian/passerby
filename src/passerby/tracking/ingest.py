"""Turn one tracker hit into a visit and an event.

See notes/03-arch.md, "Ingest pipeline", for the steps and their order.
"""

from __future__ import annotations

import enum
import ipaddress
import logging
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from hashlib import sha256
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import user_agents
from sqlalchemy import delete, func, select

from passerby.filtering.rules import (
    InstanceRules,
    ProjectRules,
    RequestFacts,
    classify,
    instance_rules,
    is_robot,
)
from passerby.projects.models import (
    HostPattern,
    Project,
    Site,
    UnclaimedHost,
    candidate_patterns,
    host_of,
    is_trackable_hostname,
    normalize_hostname,
    referrer_host,
)
from passerby.tracking.models import (
    DailySalt,
    DeviceType,
    Event,
    EventType,
    Visit,
    campaign_query,
    without_query,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from urllib.parse import SplitResult

    from sqlalchemy.ext.asyncio import AsyncSession
    from user_agents.parsers import UserAgent

    from passerby.config import Settings
    from passerby.tracking.geoip import Locator

log = logging.getLogger(__name__)

MAX_URL_LENGTH = 2048
# The screen classes the tracker sends, by the screen's width: under 576,
# 992 and 1440 CSS pixels, and wider.
SCREEN_CLASSES = frozenset({"phone", "tablet", "laptop", "desktop"})
# Anyone can send hits naming any hostname: past this many listed, new
# unclaimed hostnames are ignored (known ones are still counted).
MAX_UNCLAIMED_HOSTS = 1000
# How often a page showing the opt-out switch is noted on its site, at most.
OPTOUT_NOTED = timedelta(hours=1)


class Outcome(enum.Enum):
    """What happened to a hit. Never reported to the client."""

    RECORDED = "recorded"
    INVALID = "invalid"
    FORGED = "forged"
    UNTRACKABLE = "untrackable"
    UNCLAIMED = "unclaimed"
    INACTIVE = "inactive"
    DNT = "dnt"
    IGNORED_IP = "ignored-ip"
    IGNORED_PATH = "ignored-path"
    # A heartbeat whose page view isn't in a current visit: the visit ended
    # (a tab hidden for long, a new day's salt), and it starts no new one.
    EXPIRED = "expired"


def kept_referrer(url: str, hostname: str) -> tuple[str, str]:
    """A referrer as kept, and its host as the rules judge it: both empty
    for navigation within the site, or what isn't an address."""
    referrer = without_query(url)[:MAX_URL_LENGTH]
    external = referrer_host(host_of(referrer), hostname)
    return (referrer if external else ""), external


# A client's address, as ipware parsed it.
IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


@dataclass(frozen=True)
class PageMeasures:
    """What a page view's heartbeats measure: the deepest scroll, as a
    percentage, and the Core Web Vitals so far. None: not measured."""

    scroll: int | None = None
    lcp_ms: float | None = None
    inp_ms: float | None = None
    cls: float | None = None

    def apply(self, event: Event) -> None:
        """Keep what this hit measured; the scroll only grows."""
        if self.scroll is not None:
            event.scroll = max(event.scroll or 0, self.scroll)
        for name in ("lcp_ms", "inp_ms", "cls"):
            if (value := getattr(self, name)) is not None:
                setattr(event, name, value)


@dataclass(frozen=True)
class Hit:
    """A hit as received, before any lookup."""

    url: str
    referrer: str = ""
    load_time: float | None = None
    webdriver: bool = False
    event_id: str = ""
    # The tracker's word that this hit is about the page view `event_id`,
    # already sent. Older trackers don't say so.
    heartbeat: bool = False
    ip: IPAddress | None = None
    user_agent: str = ""
    accept_language: str = ""
    # The page's origin as sent by the browser. None for the pixel, which
    # browsers load without one; the URL then comes from the Referer.
    origin: str | None = None
    dnt: bool = False
    # The page shows the opt-out switch.
    optout_shown: bool = False
    # A custom event (the tracker's `track()` or a `data-event` click), with
    # its properties; empty for a page view or a heartbeat.
    event_name: str = ""
    properties: dict[str, str] = field(default_factory=dict)
    # From the tracker, checked by its route: for a new visit, the screen's
    # class and the browser's language; for a page view and its heartbeats,
    # how it went (the latest values are kept).
    screen: str = ""
    language: str = ""
    not_found: bool = False
    page: PageMeasures = PageMeasures()


def major(version: tuple[int | str, ...]) -> str:
    """A user agent's major version, as text: "" when it has none."""
    return str(version[0])[:8] if version else ""


def is_dnt_enabled(headers: Mapping[str, str]) -> bool:
    """Do Not Track or Global Privacy Control is set."""
    return (
        headers.get("dnt", "0").strip() == "1"
        or headers.get("sec-gpc", "0").strip() == "1"
    )


def hash_visitor(salt: str, project: Project, ip: str, user_agent: str) -> str:
    data = "\0".join((salt, str(project.id), ip, user_agent))
    return sha256(data.encode()).hexdigest()


async def find_project(db: AsyncSession, hostname: str) -> Project | None:
    """The project whose most specific pattern matches the hostname."""
    candidates = candidate_patterns(hostname)
    rows = await db.execute(
        select(HostPattern.pattern, Project)
        .join(Project)
        .where(HostPattern.pattern.in_(candidates))
    )
    by_pattern = dict(rows.tuples().all())
    for candidate in candidates:  # most specific first
        if candidate in by_pattern:
            return by_pattern[candidate]
    return None


async def get_site(db: AsyncSession, project: Project, hostname: str) -> Site:
    """The project's site for a hostname, created on first use."""
    # ponytail: two simultaneous first hits on a new hostname race on the
    # unique constraint and one fails; the next hit succeeds.
    site = await db.scalar(
        select(Site).where(Site.project_id == project.id, Site.hostname == hostname)
    )
    if site is None:
        site = Site(project_id=project.id, hostname=hostname)
        db.add(site)
        await db.flush()
    return site


def get_device_type(ua: UserAgent) -> DeviceType:
    """Device category from a parsed user agent."""
    if is_robot(ua):
        return DeviceType.ROBOT
    if ua.is_mobile:
        return DeviceType.PHONE
    if ua.is_tablet:
        return DeviceType.TABLET
    if ua.is_pc:
        return DeviceType.DESKTOP
    return DeviceType.OTHER


class Ingestor:
    """Records hits. One instance per request, sharing its DB session."""

    def __init__(self, db: AsyncSession, settings: Settings, geoip: Locator) -> None:
        self.db = db
        self.settings = settings
        self.geoip = geoip

    async def record(self, hit: Hit, now: datetime) -> Outcome:
        try:
            url = urlsplit(hit.url[:MAX_URL_LENGTH])
        except ValueError:
            return Outcome.INVALID
        if url.scheme not in {"http", "https"} or not url.hostname:
            return Outcome.INVALID
        hostname = normalize_hostname(url.hostname)

        origin = hit.origin
        if origin is not None and normalize_hostname(host_of(origin)) != hostname:
            return Outcome.FORGED

        admitted = await self._admit(hit, hostname, url.path or "/", now)
        if isinstance(admitted, Outcome):
            return admitted
        site = await get_site(self.db, admitted, hostname)
        if site.archived_at is not None:
            return Outcome.INACTIVE
        _note_optout(site, hit, url.path or "/", now)
        return await self._store(admitted, site, hit, url, now)

    async def _admit(
        self, hit: Hit, hostname: str, path: str, now: datetime
    ) -> Project | Outcome:
        """The project to record the hit in, or why it isn't recorded."""
        project = await find_project(self.db, hostname)
        if project is None:
            if not is_trackable_hostname(hostname):
                return Outcome.UNTRACKABLE
            await self._count_unclaimed(hostname, now)
            return Outcome.UNCLAIMED
        if not project.is_active:
            return Outcome.INACTIVE
        return _dropped(project, hit, path) or project

    async def _store(
        self,
        project: Project,
        site: Site,
        hit: Hit,
        url: SplitResult,
        now: datetime,
    ) -> Outcome:
        salt = await self._get_salt(now)
        visitor_hash = hash_visitor(salt, project, str(hit.ip or ""), hit.user_agent)
        await self._one_at_a_time(visitor_hash)

        visit = await self._find_visit(project, visitor_hash, now)
        event = None
        if visit is not None and hit.event_id and not hit.event_name:
            event = await self.db.scalar(
                select(Event)
                .where(Event.visit_id == visit.id)
                .where(Event.client_id == hit.event_id)
            )
        if event is None and hit.heartbeat:
            return Outcome.EXPIRED
        is_new_visit = visit is None
        referrer, external = kept_referrer(hit.referrer, site.hostname)
        query = campaign_query(url.query)
        if project.consent_exempt:  # the referrer's host alone, no campaign
            referrer, query = "", ""
        if visit is None:
            rules = await instance_rules(self.db)
            visit = self._new_visit(project, visitor_hash, hit, external, now, rules)
            self.db.add(visit)
            await self.db.flush()
        visit.last_seen_at = now

        if event is not None:  # a heartbeat
            event.last_seen_at = now
            event.not_found = event.not_found or hit.not_found
            hit.page.apply(event)
        else:
            # Any event after the first, a custom one too, makes the visit
            # more than a bounce.
            event = self._new_event(
                visit, site, hit, url.path, query, referrer, external, now
            )
            self.db.add(event)
            if event.type is EventType.PAGEVIEW:
                event.not_found = hit.not_found
                hit.page.apply(event)
                visit.exit_path = event.path
                if visit.entry_path is None:
                    visit.entry_path, visit.entry_query = event.path, event.query
            if not is_new_visit:
                visit.is_bounce = False
        await self.db.flush()
        return Outcome.RECORDED

    async def _one_at_a_time(self, visitor_hash: str) -> None:
        """A visitor's hits, one after the other until each commits: two at
        once (a page view and the heartbeat of the page left) would each
        find no visit and start one."""
        # ponytail: PostgreSQL only; SQLite is for development.
        if self.db.get_bind().dialect.name == "postgresql":
            key = int(visitor_hash[:15], 16)  # 60 bits: fits a bigint
            await self.db.execute(select(func.pg_advisory_xact_lock(key)))

    async def _count_unclaimed(self, hostname: str, now: datetime) -> None:
        host = await self.db.scalar(
            select(UnclaimedHost).where(UnclaimedHost.hostname == hostname)
        )
        if host is None:
            count = select(func.count(UnclaimedHost.id))
            listed = (await self.db.execute(count)).scalar_one()
            if listed >= MAX_UNCLAIMED_HOSTS:
                log.debug("Unclaimed hostname list full; ignoring %s", hostname)
                return
            self.db.add(
                UnclaimedHost(
                    hostname=hostname, hits=1, first_seen_at=now, last_seen_at=now
                )
            )
        else:
            # Counted by the database: concurrent hits each add theirs.
            host.hits = UnclaimedHost.hits + 1
            host.last_seen_at = now
        await self.db.flush()

    async def _get_salt(self, now: datetime) -> str:
        """Today's salt, created on first use, when older salts are deleted."""
        today = now.date()
        salt = await self.db.scalar(
            select(DailySalt.value).where(DailySalt.day == today)
        )
        if salt is None:
            # ponytail: same race as get_site, once a day.
            await self.db.execute(
                delete(DailySalt).where(DailySalt.day < today - timedelta(days=1))
            )
            salt = secrets.token_hex(32)
            self.db.add(DailySalt(day=today, value=salt))
            await self.db.flush()
        return salt

    async def _find_visit(
        self, project: Project, visitor_hash: str, now: datetime
    ) -> Visit | None:
        return await self.db.scalar(
            select(Visit)
            .where(Visit.project_id == project.id)
            .where(Visit.visitor_hash == visitor_hash)
            .where(Visit.last_seen_at > now - self.settings.visit_timeout)
            .order_by(Visit.last_seen_at.desc())
            .limit(1)
        )

    def _new_visit(
        self,
        project: Project,
        visitor_hash: str,
        hit: Hit,
        external_referrer: str,
        now: datetime,
        rules: InstanceRules,
    ) -> Visit:
        ua = user_agents.parse(hit.user_agent)
        geo = self.geoip.lookup(hit.ip) if hit.ip else None
        facts = RequestFacts(
            user_agent=ua,
            raw_user_agent=hit.user_agent,
            accept_language=hit.accept_language,
            webdriver=hit.webdriver,
            country=geo.country if geo else "",
            asn=geo.asn if geo else None,
            referrer_host=external_referrer,
        )
        return Visit(
            project_id=project.id,
            visitor_hash=visitor_hash,
            started_at=now,
            last_seen_at=now,
            browser=ua.browser.family or "",
            os=ua.os.family or "",
            browser_version=major(ua.browser.version),
            os_version=major(ua.os.version),
            screen=hit.screen,
            language=hit.language,
            device_type=get_device_type(ua),
            country=facts.country,
            asn=facts.asn,
            asn_org=geo.asn_org if geo else "",
            excluded_reason=classify(facts, ProjectRules.of(project), rules),
        )

    @staticmethod
    def _new_event(
        visit: Visit,
        site: Site,
        hit: Hit,
        path: str,
        query: str,
        referrer: str,
        external_referrer: str,
        now: datetime,
    ) -> Event:
        return Event(
            visit_id=visit.id,
            project_id=visit.project_id,
            site_id=site.id,
            client_id=hit.event_id[:64],
            excluded=visit.excluded_reason is not None,
            occurred_at=now,
            last_seen_at=now,
            path=path or "/",
            query=query,
            referrer=referrer,
            referrer_host=external_referrer,
            load_time=hit.load_time,  # checked by the tracker's route
            type=EventType.CUSTOM if hit.event_name else EventType.PAGEVIEW,
            name=hit.event_name,
            properties=hit.properties,
        )


def _note_optout(site: Site, hit: Hit, path: str, now: datetime) -> None:
    """Note the page showing the opt-out switch: when it changes, and at most
    every OPTOUT_NOTED otherwise, since each write locks the site's row."""
    if not hit.optout_shown:
        return
    seen = site.optout_seen_at
    if site.optout_path != path or seen is None or now - seen >= OPTOUT_NOTED:
        site.optout_path, site.optout_seen_at = path, now


def _dropped(project: Project, hit: Hit, path: str) -> Outcome | None:
    """Why the project's own settings drop the hit, if they do."""
    if hit.dnt and project.respect_dnt:
        return Outcome.DNT
    if hit.ip and any(hit.ip in net for net in project.get_ignored_networks()):
        return Outcome.IGNORED_IP
    if project.ignores_path(path):
        return Outcome.IGNORED_PATH
    return None
