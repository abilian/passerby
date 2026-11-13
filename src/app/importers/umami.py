"""Import history from an Umami v2/v3 PostgreSQL dump (plain SQL, pg_dump).

The dump is read directly, without restoring it: only the COPY blocks of
the `website`, `session` and `website_event` tables are used.

- Each Umami visit becomes a Visit, each page view (or custom event) an
  Event; Umami's ids are kept, so a new import replaces the previous one.
- Each Umami website gets a project, named after it and claiming its
  domain, unless a project already claims that domain.
- Events go to the project claiming their hostname, like live hits.
  Hostnames no project claims (staging sites, localhost…) are skipped and
  reported: add patterns and import again to include them.
- For each site, the import stops at the first visit recorded by our own
  tracker, so a period tracked by both isn't counted twice.
- Umami keeps no IP address or user agent: of the filtering rules, only
  those on countries and referrers apply (the instance's and the
  project's), not those on bots or networks.
- A dump that isn't one (a row with the wrong number of fields, an id or
  a timestamp that isn't) stops the import with UmamiDumpError.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, NamedTuple
from uuid import UUID

from sqlalchemy import delete, func, insert, select

from app.litestar_app.ingest import find_project, get_site
from app.litestar_app.rules import (
    InstanceRules,
    ProjectRules,
    classify_stored,
    instance_rules,
)
from app.models import (
    DeviceType,
    Event,
    EventType,
    ExcludedReason,
    HostPattern,
    Project,
    Site,
    Source,
    User,
    Visit,
)
from app.models.project import normalize_hostname, parse_pattern, referrer_host
from app.models.visit import campaign_query

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator
    from pathlib import Path

    from sqlalchemy.ext.asyncio import AsyncSession

BATCH_SIZE = 5000

_COPY = re.compile(r'^COPY (?:"?public"?\.)?"?(\w+)"? \((.*)\) FROM stdin;$')
_ESCAPE = re.compile(r"\\(.)")
_ESCAPES = {"t": "\t", "n": "\n", "r": "\r", "b": "\b", "f": "\f", "v": "\v"}

# Umami's browser names → the families our user-agent parser reports.
BROWSERS = {
    "chrome": "Chrome",
    "chromium-webview": "Chrome Mobile WebView",
    "crios": "Chrome Mobile iOS",
    "edge": "Edge",
    "edge-chromium": "Edge",
    "edge-ios": "Edge Mobile",
    "facebook": "Facebook",
    "firefox": "Firefox",
    "fxios": "Firefox iOS",
    "ie": "IE",
    "instagram": "Instagram",
    "ios": "Mobile Safari",
    "ios-webview": "Mobile Safari UI/WKWebView",
    "miui": "MiuiBrowser",
    "opera": "Opera",
    "safari": "Safari",
    "samsung": "Samsung Internet",
    "silk": "Amazon Silk",
    "yandexbrowser": "Yandex Browser",
}
DEVICES = {
    "desktop": DeviceType.DESKTOP,
    "laptop": DeviceType.DESKTOP,
    "mobile": DeviceType.PHONE,
    "tablet": DeviceType.TABLET,
}


Row = dict[str, str | None]


class UmamiDumpError(Exception):
    """The file isn't a usable Umami dump."""


def _unescape(value: str) -> str | None:
    """A COPY text field: \\N is NULL, backslash escapes are decoded."""
    if value == r"\N":
        return None
    return _ESCAPE.sub(lambda m: _ESCAPES.get(m.group(1), m.group(1)), value)


def read_copy(path: Path, table: str) -> Iterator[Row]:
    """The rows of one table's COPY block, as dicts keyed by column."""
    with path.open(encoding="utf-8") as lines:
        for line in lines:
            match = _COPY.match(line.rstrip("\n"))
            if match and match.group(1) == table:
                columns = [c.strip().strip('"') for c in match.group(2).split(",")]
                break
        else:
            msg = f"No data for table {table!r} in {path}"
            raise UmamiDumpError(msg)
        for line in lines:
            if line == "\\.\n":
                return
            values = line.rstrip("\n").split("\t")
            if len(values) != len(columns):
                msg = f"A {table} row with {len(values)} fields, not {len(columns)}"
                raise UmamiDumpError(msg)
            yield dict(zip(columns, map(_unescape, values), strict=True))


def parse_id(value: str | None, what: str) -> UUID:
    """One of Umami's ids, all UUIDs."""
    try:
        return UUID(value or "")
    except ValueError as e:
        msg = f"Not a {what} id: {value!r}"
        raise UmamiDumpError(msg) from e


def parse_timestamp(value: str) -> datetime:
    """A timestamp as PostgreSQL writes it, e.g. `2025-05-08 23:32:02.54+00`.
    Always with an offset: Umami's columns are `timestamptz`."""
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        parsed = None
    if parsed is None or parsed.tzinfo is None:
        msg = f"Not a timestamp: {value!r}"
        raise UmamiDumpError(msg)
    return parsed


def browser_name(value: str | None) -> str:
    return BROWSERS.get(value or "", value or "")


def os_name(value: str | None) -> str:
    if not value:
        return ""
    if value.startswith("Windows"):
        return "Windows"
    return {"Mac OS": "Mac OS X", "Android OS": "Android"}.get(value, value)


@dataclass
class Report:
    """What an import did, or would do in a dry run."""

    visits: int = 0
    events: int = 0
    by_hostname: Counter[str] = field(default_factory=Counter)
    unclaimed: Counter[str] = field(default_factory=Counter)
    after_cutoff: Counter[str] = field(default_factory=Counter)
    # (project name, pattern) of the projects made for Umami websites.
    created_projects: list[tuple[str, str]] = field(default_factory=list)


class _Session(NamedTuple):
    browser: str
    os: str
    device_type: DeviceType
    country: str


NO_SESSION = _Session("", "", DeviceType.OTHER, "")


@dataclass
class _Visit:
    target: _Target
    session: _Session
    session_id: str
    started_at: datetime
    last_seen_at: datetime
    pageviews: int = 0
    entry_referrer_host: str = ""
    # Once all its events are read (see classify).
    excluded_reason: ExcludedReason | None = None

    @property
    def project(self) -> Project:
        return self.target.project

    def classify(self, rules: InstanceRules) -> None:
        """Umami keeps no IP or user agent: only the country and referrer
        rules apply."""
        self.excluded_reason = classify_stored(
            None, self.session.country, self.entry_referrer_host, self.target.own, rules
        )

    @property
    def excluded(self) -> bool:
        return self.excluded_reason is not None


@dataclass
class _Target:
    project: Project
    cutoff: datetime | None  # first native event on this hostname
    own: ProjectRules  # the project's rules, parsed once


class UmamiImporter:
    def __init__(self, db: AsyncSession, path: Path, owner: User) -> None:
        self.db = db
        self.path = path
        self.owner = owner
        self.report = Report()
        self._targets: dict[str, _Target | None] = {}
        self._sites: dict[str, Site] = {}

    async def run(self, *, dry_run: bool = False) -> Report:
        """Import, or with `dry_run`, report what an import would do."""
        rules = await instance_rules(self.db)
        if not dry_run:
            return await self._run(rules, dry_run=False)
        # The projects to create must exist for the counts to be right:
        # create them in a savepoint, then roll it back.
        savepoint = await self.db.begin_nested()
        try:
            return await self._run(rules, dry_run=True)
        finally:
            await savepoint.rollback()

    async def _run(self, rules: InstanceRules, *, dry_run: bool) -> Report:
        websites = list(read_copy(self.path, "website"))
        await self._create_projects(websites)
        domains = {row["website_id"]: row["domain"] or "" for row in websites}
        sessions = {
            row["session_id"]: _Session(
                browser_name(row["browser"]),
                os_name(row["os"]),
                DEVICES.get(row["device"] or "", DeviceType.OTHER),
                (row["country"] or "").strip(),
            )
            for row in read_copy(self.path, "session")
        }

        # First pass: which events to keep, and the visits they make up.
        visits: dict[str, _Visit] = {}
        async for row, hostname, target, at in self._events(domains, self.report):
            visit_id = row["visit_id"] or ""
            visit = visits.get(visit_id)
            if visit is None:
                session_id = row["session_id"] or ""
                session = sessions.get(session_id, NO_SESSION)
                visit = _Visit(target, session, session_id, at, at)
                visits[visit_id] = visit
            elif visit.target.project is not target.project:
                continue  # a visit spanning projects: keep its first part
            self.report.by_hostname[hostname] += 1  # an event to import
            if at <= visit.started_at:  # the entry page so far
                visit.entry_referrer_host = referrer_host(
                    row["referrer_domain"] or "", hostname
                )
            visit.started_at = min(visit.started_at, at)
            visit.last_seen_at = max(visit.last_seen_at, at)
            if row["event_type"] == "1":
                visit.pageviews += 1
        for visit in visits.values():
            visit.classify(rules)
        self.report.visits = len(visits)
        if dry_run:
            self.report.events = sum(self.report.by_hostname.values())
            return self.report

        await self._delete_previous_import()
        await self._insert(Visit, self._visit_rows(visits))
        # Second pass: the events themselves, counted by the first.
        await self._insert(Event, self._event_rows(domains, visits))
        self.report.events = sum(self.report.by_hostname.values())
        return self.report

    async def _create_projects(self, websites: list[Row]) -> None:
        """A project for each website whose domain no project claims."""
        for website in websites:
            try:
                pattern = parse_pattern(website["domain"] or "")
            except ValueError:
                continue  # no usable domain: its events are reported
            if await find_project(self.db, pattern):
                continue
            name = website["name"] or pattern
            self.db.add(
                Project(
                    name=name,
                    owner_id=self.owner.id,
                    host_patterns=[HostPattern(pattern=pattern)],
                )
            )
            await self.db.flush()
            self.report.created_projects.append((name, pattern))

    async def _events(
        self, domains: dict[str | None, str], report: Report | None = None
    ) -> AsyncIterator[tuple[Row, str, _Target, datetime]]:
        """Events whose hostname a project claims, before that site's
        first native event, with their hostname, project and time. Counts
        the others in `report`, if given (the first pass)."""
        for row in read_copy(self.path, "website_event"):
            hostname = normalize_hostname(
                row["hostname"] or domains.get(row["website_id"], "")
            )
            target = await self._target(hostname)
            if target is None:
                if report is not None:
                    report.unclaimed[hostname] += 1
                continue
            at = parse_timestamp(row["created_at"] or "")
            if target.cutoff is not None and at >= target.cutoff:
                if report is not None:
                    report.after_cutoff[hostname] += 1
                continue
            yield row, hostname, target, at

    async def _target(self, hostname: str) -> _Target | None:
        if hostname not in self._targets:
            project = await find_project(self.db, hostname) if hostname else None
            target = None
            if project is not None:
                cutoff = await self.db.scalar(
                    select(func.min(Event.occurred_at))
                    .join(Site, Site.id == Event.site_id)
                    .where(Site.hostname == hostname)
                    .where(Event.source == Source.NATIVE)
                )
                target = _Target(project, cutoff, ProjectRules.of(project))
            self._targets[hostname] = target
        return self._targets[hostname]

    async def _delete_previous_import(self) -> None:
        await self.db.execute(delete(Event).where(Event.source == Source.UMAMI))
        await self.db.execute(delete(Visit).where(Visit.source == Source.UMAMI))

    async def _visit_rows(
        self, visits: dict[str, _Visit]
    ) -> AsyncIterator[dict[str, Any]]:
        for visit_id, visit in visits.items():
            session = visit.session
            yield {
                "id": parse_id(visit_id, "visit"),
                "project_id": visit.project.id,
                # Umami's session id: a per-visitor hash on Umami's side.
                "visitor_hash": visit.session_id,
                "started_at": visit.started_at,
                "last_seen_at": visit.last_seen_at,
                "browser": session.browser,
                "os": session.os,
                "device_type": session.device_type,
                "country": session.country,
                "is_bounce": visit.pageviews <= 1,
                "excluded_reason": visit.excluded_reason,
                "source": Source.UMAMI,
            }

    async def _event_rows(
        self, domains: dict[str | None, str], visits: dict[str, _Visit]
    ) -> AsyncIterator[dict[str, Any]]:
        async for row, hostname, target, at in self._events(domains):
            visit = visits.get(row["visit_id"] or "")
            if visit is None or visit.project is not target.project:
                continue
            site = await self._site(target.project, hostname)
            referrer_domain = row["referrer_domain"] or ""
            external = referrer_host(row["referrer_domain"] or "", hostname)
            referrer = ""
            if external:
                referrer = f"https://{referrer_domain}{row['referrer_path'] or ''}"
            custom = row["event_type"] == "2"
            yield {
                "id": parse_id(row["event_id"], "event"),
                "visit_id": parse_id(row["visit_id"], "visit"),
                "project_id": target.project.id,
                "site_id": site.id,
                "type": EventType.CUSTOM if custom else EventType.PAGEVIEW,
                "name": (row["event_name"] or "") if custom else "",
                "occurred_at": at,
                "last_seen_at": at,
                "path": row["url_path"] or "/",
                "query": campaign_query(row["url_query"] or ""),
                "referrer": referrer,
                "referrer_host": external,
                "excluded": visit.excluded,
                "source": Source.UMAMI,
            }

    async def _site(self, project: Project, hostname: str) -> Site:
        if hostname not in self._sites:
            self._sites[hostname] = await get_site(self.db, project, hostname)
        return self._sites[hostname]

    async def _insert(
        self, model: type[Visit | Event], rows: AsyncIterator[dict[str, Any]]
    ) -> None:
        """Insert rows in batches."""
        batch: list[dict[str, Any]] = []
        async for row in rows:
            batch.append(row)
            if len(batch) == BATCH_SIZE:
                await self.db.execute(insert(model), batch)
                batch = []
        if batch:
            await self.db.execute(insert(model), batch)
