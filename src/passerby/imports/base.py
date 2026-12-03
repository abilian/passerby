"""What every import does, whatever the tool it reads from.

A source reads its dump into hits: page views and custom events, each with
what the tool knew of its visit. The rest is the same for every source:

- Each of the tool's websites gets a project, named after it and claiming
  its domain, unless a project already claims that domain.
- Hits go to the project claiming their hostname, like live hits.
  Hostnames no project claims (staging sites, localhost…) are skipped and
  reported: add patterns and import again to include them.
- On each site, an import stops at the first visit of a source that comes
  before it in SOURCES (our tracker, then Umami, then Matomo, then CSV
  files), so a period two tools tracked isn't counted twice. Import Umami
  before Matomo.
- A visit spanning projects keeps its first part.
- The filtering rules judge what the tools kept: the browser's name, the
  country and the entry referrer; no IP address, so no network.
- Importing again replaces what the previous import from that tool brought
  to the projects it fills; other projects keep theirs (another
  organization's, say). The ids of visits and events are the tool's, made
  unique per project: two tools' dumps, or two Matomo instances', can
  number theirs alike.
"""

from __future__ import annotations

import gzip
from abc import ABC, abstractmethod
from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar
from uuid import UUID, uuid5

from sqlalchemy import delete, func, insert, select

from passerby.filtering.rules import (
    InstanceRules,
    ProjectRules,
    classify_imported,
    instance_rules,
)
from passerby.projects.models import HostPattern, Project, Site, parse_pattern
from passerby.tracking.ingest import find_project, get_site, kept_referrer
from passerby.tracking.models import (
    DeviceType,
    Event,
    EventType,
    Source,
    Visit,
    campaign_query,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator
    from datetime import datetime
    from pathlib import Path
    from typing import TextIO

    from sqlalchemy.ext.asyncio import AsyncSession

    from passerby.filtering.models import ExcludedReason

BATCH_SIZE = 5000

# On each site, an import stops where a source before it starts.
SOURCES = (Source.NATIVE, Source.UMAMI, Source.MATOMO, Source.CSV)


class DumpError(Exception):
    """The file isn't a usable dump."""


def in_project(project: Project, tool_id: UUID) -> UUID:
    """A visit's or an event's id: the tool's, made unique to the project."""
    return uuid5(project.id, str(tool_id))


def open_dump(path: Path) -> TextIO:
    """A dump file, compressed with gzip or not; a byte order mark, which
    Excel writes, is skipped."""
    if path.suffix == ".gz":
        return gzip.open(path, "rt", encoding="utf-8-sig")
    return path.open(encoding="utf-8-sig")


@dataclass(frozen=True, slots=True)
class Visitor:
    """What a tool knew of who made a visit."""

    visitor_hash: str
    browser: str
    os: str
    device_type: DeviceType
    country: str


@dataclass(frozen=True, slots=True)
class Hit:
    """A page view or a custom event, as a tool recorded it."""

    visit_id: UUID
    event_id: UUID
    visitor: Visitor
    hostname: str  # normalized
    at: datetime
    path: str
    query: str  # whole: only the UTM parameters are kept
    referrer: str  # whole, or empty
    type: EventType = EventType.PAGEVIEW
    name: str = ""  # a custom event's


@dataclass
class Report:
    """What an import did, or would do in a dry run."""

    visits: int = 0
    events: int = 0
    by_hostname: Counter[str] = field(default_factory=Counter)
    unclaimed: Counter[str] = field(default_factory=Counter)
    after_cutoff: Counter[str] = field(default_factory=Counter)
    # (project name, pattern) of the projects made for the tool's websites.
    created_projects: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class _Target:
    project: Project
    cutoff: datetime | None  # first visit of a source that comes before
    own: ProjectRules  # the project's rules, parsed once


@dataclass
class _Visit:
    target: _Target
    visitor: Visitor
    started_at: datetime
    last_seen_at: datetime
    pageviews: int = 0
    entry_referrer_host: str = ""
    # The first and last page views so far: (when, path, query).
    entry: tuple[datetime, str, str] | None = None
    exit: tuple[datetime, str] | None = None
    # Once all its hits are read (see classify).
    excluded_reason: ExcludedReason | None = None

    @property
    def project(self) -> Project:
        return self.target.project

    def classify(self, rules: InstanceRules) -> None:
        self.excluded_reason = classify_imported(
            self.visitor.browser,
            self.visitor.country,
            self.entry_referrer_host,
            self.target.own,
            rules,
        )

    @property
    def excluded(self) -> bool:
        return self.excluded_reason is not None


class Importer(ABC):
    source: ClassVar[Source]

    def __init__(
        self,
        db: AsyncSession,
        path: Path,
        organization_id: str,
        project: Project | None = None,
    ) -> None:
        """Into the projects claiming the hits' hostnames, those made for the
        tool's websites in the organization; with `project`, into it alone,
        the others' hostnames reported as unclaimed (an import by one
        project's owner, from the app)."""
        self.db = db
        self.path = path
        self.organization_id = organization_id
        self.project = project
        self.report = Report()
        self._targets: dict[str, _Target | None] = {}
        self._sites: dict[str, Site] = {}

    @abstractmethod
    def websites(self) -> list[tuple[str, str]]:
        """The tool's websites: name and domain (or address)."""

    @abstractmethod
    def hits(self) -> Iterator[Hit]:
        """The dump's hits. Read twice, so as not to hold them all."""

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
        await self._create_projects(self.websites())

        # First pass: which hits to keep, and the visits they make up.
        visits: dict[UUID, _Visit] = {}
        async for hit, target in self._kept(self.report):
            visit = visits.get(hit.visit_id)
            if visit is None:
                visit = _Visit(target, hit.visitor, hit.at, hit.at)
                visits[hit.visit_id] = visit
            elif visit.project is not target.project:
                continue  # a visit spanning projects: keep its first part
            self.report.by_hostname[hit.hostname] += 1  # an event to import
            if hit.at <= visit.started_at:  # the entry page so far
                _, visit.entry_referrer_host = kept_referrer(hit.referrer, hit.hostname)
            visit.started_at = min(visit.started_at, hit.at)
            visit.last_seen_at = max(visit.last_seen_at, hit.at)
            if hit.type is EventType.PAGEVIEW:
                visit.pageviews += 1
                path = hit.path or "/"
                if visit.entry is None or hit.at < visit.entry[0]:
                    visit.entry = (hit.at, path, campaign_query(hit.query))
                if visit.exit is None or hit.at >= visit.exit[0]:
                    visit.exit = (hit.at, path)
        for visit in visits.values():
            visit.classify(rules)
        self.report.visits = len(visits)
        self.report.events = sum(self.report.by_hostname.values())
        if not dry_run:
            await self._write(visits)
        return self.report

    async def _write(self, visits: dict[UUID, _Visit]) -> None:
        """The visits and their events, in place of what the tool brought
        to their projects before."""
        filled = {visit.project.id for visit in visits.values()}
        for model in (Event, Visit):
            await self.db.execute(
                delete(model).where(
                    model.source == self.source, model.project_id.in_(filled)
                )
            )
        await self._insert(Visit, self._visit_rows(visits))
        # Second pass: the events themselves, counted by the first.
        await self._insert(Event, self._event_rows(visits))

    async def _create_projects(self, websites: list[tuple[str, str]]) -> None:
        """A project for each website whose domain no project claims."""
        for name, domain in websites:
            try:
                pattern = parse_pattern(domain)
            except ValueError:
                continue  # no usable domain: its hits are reported
            if await find_project(self.db, pattern):
                continue
            self.db.add(
                Project(
                    name=name or pattern,
                    organization_id=self.organization_id,
                    host_patterns=[HostPattern(pattern=pattern)],
                )
            )
            await self.db.flush()
            self.report.created_projects.append((name or pattern, pattern))

    async def _kept(
        self, report: Report | None = None
    ) -> AsyncIterator[tuple[Hit, _Target]]:
        """Hits whose hostname a project claims, before that site's cutoff,
        with their target. Counts the others in `report`, if given (the
        first pass)."""
        for hit in self.hits():
            target = await self._target(hit.hostname)
            if target is None:
                if report is not None:
                    report.unclaimed[hit.hostname] += 1
                continue
            if target.cutoff is not None and hit.at >= target.cutoff:
                if report is not None:
                    report.after_cutoff[hit.hostname] += 1
                continue
            yield hit, target

    async def _target(self, hostname: str) -> _Target | None:
        if hostname not in self._targets:
            project = await find_project(self.db, hostname) if hostname else None
            if self.project is not None and project and project.id != self.project.id:
                project = None
            target = None
            if project is not None:
                before = SOURCES[: SOURCES.index(self.source)]
                cutoff = await self.db.scalar(
                    select(func.min(Event.occurred_at))
                    .join(Site, Site.id == Event.site_id)
                    .where(Site.hostname == hostname)
                    .where(Event.source.in_(before))
                )
                target = _Target(project, cutoff, ProjectRules.of(project))
            self._targets[hostname] = target
        return self._targets[hostname]

    async def _visit_rows(
        self, visits: dict[UUID, _Visit]
    ) -> AsyncIterator[dict[str, Any]]:
        for visit_id, visit in visits.items():
            visitor = visit.visitor
            yield {
                "id": in_project(visit.project, visit_id),
                "project_id": visit.project.id,
                "visitor_hash": visitor.visitor_hash,
                "started_at": visit.started_at,
                "last_seen_at": visit.last_seen_at,
                "browser": visitor.browser,
                "os": visitor.os,
                "device_type": visitor.device_type,
                "country": visitor.country,
                "is_bounce": visit.pageviews <= 1,
                "entry_path": visit.entry[1] if visit.entry else None,
                "entry_query": visit.entry[2] if visit.entry else "",
                "exit_path": visit.exit[1] if visit.exit else None,
                "excluded_reason": visit.excluded_reason,
                "source": self.source,
            }

    async def _event_rows(
        self, visits: dict[UUID, _Visit]
    ) -> AsyncIterator[dict[str, Any]]:
        async for hit, target in self._kept():
            visit = visits.get(hit.visit_id)
            if visit is None or visit.project is not target.project:
                continue
            site = await self._site(target.project, hit.hostname)
            referrer, external = kept_referrer(hit.referrer, hit.hostname)
            yield {
                "id": in_project(target.project, hit.event_id),
                "visit_id": in_project(target.project, hit.visit_id),
                "project_id": target.project.id,
                "site_id": site.id,
                "type": hit.type,
                "name": hit.name,
                "occurred_at": hit.at,
                "last_seen_at": hit.at,
                "path": hit.path or "/",
                "query": campaign_query(hit.query),
                "referrer": referrer,
                "referrer_host": external,
                "excluded": visit.excluded,
                "source": self.source,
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
