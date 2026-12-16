"""What the checks say of a project's watched sites: up or down, how often
they answered, how fast, and the incidents."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import httpx
from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import aliased

from passerby.liveness.checks import CHECKS_KEPT
from passerby.liveness.models import Incident, LivenessCheck
from passerby.projects.models import Site, normalize_hostname

if TYPE_CHECKING:
    from collections.abc import Collection
    from datetime import datetime
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession


def latest_check(check: type[LivenessCheck], *, with_cert: bool = False) -> Any:
    """The moment of the latest check of `check`'s site (that read its
    certificate, `with_cert`), for a query that keeps that check alone; over
    its own alias, so that it correlates with the outer query's check, not
    with everything."""
    earlier = aliased(LivenessCheck)
    stmt = select(func.max(earlier.checked_at)).where(earlier.site_id == check.site_id)
    if with_cert:
        stmt = stmt.where(earlier.cert_expires_at.is_not(None))
    return stmt.scalar_subquery()


@dataclass(frozen=True)
class Uptime:
    """A watched site, as its checks of the last CHECKS_KEPT found it."""

    site: Site
    last: LivenessCheck | None  # None until the first check
    availability: float | None  # the share of checks it answered, in %
    response_ms: float | None  # the average time of its answers
    down_since: datetime | None  # the open incident's start


def watchable(url: str, hostname: str) -> bool:
    """Whether a site may be checked at this address: http or https, on the
    site's own hostname (`www.` or not), and one httpx can request (its parser is stricter
    than urlsplit's: a port that isn't a number, an IPv4 address past 255).
    The worker requests it: any other host would make the server probe
    addresses of someone's choice."""
    try:
        parsed = httpx.URL(url)
    except httpx.InvalidURL:
        return False
    return (
        parsed.scheme in {"http", "https"}
        and normalize_hostname(parsed.host) == hostname
    )


async def uptimes(
    db: AsyncSession, project_ids: Collection[UUID], now: datetime
) -> list[Uptime]:
    """The projects' watched sites, by hostname, with their figures."""
    sites = list(
        await db.scalars(
            select(Site)
            .where(Site.project_id.in_(project_ids), Site.liveness_url != "")
            .order_by(Site.hostname)
        )
    )
    ids = [site.id for site in sites]
    figures = {
        site_id: (total, answered, ms)
        for site_id, total, answered, ms in (
            await db.execute(
                select(
                    LivenessCheck.site_id,
                    func.count(),
                    func.sum(case((LivenessCheck.ok, 1), else_=0)),
                    func.avg(LivenessCheck.response_ms),
                )
                .where(
                    LivenessCheck.site_id.in_(ids),
                    LivenessCheck.checked_at >= now - CHECKS_KEPT,
                )
                .group_by(LivenessCheck.site_id)
            )
        ).tuples()
    }
    latest = latest_check(LivenessCheck)
    last = {
        check.site_id: check
        for check in await db.scalars(
            select(LivenessCheck).where(
                LivenessCheck.site_id.in_(ids), LivenessCheck.checked_at == latest
            )
        )
    }
    down = dict(
        (
            await db.execute(
                select(Incident.site_id, Incident.started_at).where(
                    Incident.site_id.in_(ids), Incident.ended_at.is_(None)
                )
            )
        )
        .tuples()
        .all()
    )
    result = []
    for site in sites:
        total, answered, ms = figures.get(site.id, (0, 0, None))
        result.append(
            Uptime(
                site=site,
                last=last.get(site.id),
                availability=answered * 100 / total if total else None,
                response_ms=float(ms) if ms is not None else None,
                down_since=down.get(site.id),
            )
        )
    return result


# How far back the monitoring settings list the incidents.
INCIDENTS_LISTED = timedelta(days=90)


async def incidents_between(
    db: AsyncSession, project_id: UUID, start: datetime, end: datetime
) -> list[tuple[Site, Incident]]:
    """The project's incidents that overlap [start, end), the oldest first."""
    rows = await db.execute(
        select(Site, Incident)
        .join(Incident, Incident.site_id == Site.id)
        .where(
            Site.project_id == project_id,
            Incident.started_at < end,
            or_(Incident.ended_at.is_(None), Incident.ended_at >= start),
        )
        .order_by(Incident.started_at)
    )
    return list(rows.tuples())


def uptime_pct(incidents: list[Incident], start: datetime, end: datetime) -> float:
    """The share of [start, end) a site was up, in %, as its incidents say:
    the time between their start and end (or `end`, if still open) is down,
    the rest up. Incidents are kept for good, so this goes further back than
    the checks; time before the site was watched counts as up."""
    down = sum(
        (
            min(incident.ended_at or end, end) - max(incident.started_at, start)
            for incident in incidents
            if incident.started_at < end and (incident.ended_at or end) > start
        ),
        timedelta(0),
    )
    return max(0.0, 100 - down / (end - start) * 100)
