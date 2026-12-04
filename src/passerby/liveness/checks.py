"""Checking the watched sites: one request each, the TLS certificate's expiry,
and the incidents they open or close. Run by the worker."""

from __future__ import annotations

import asyncio
import ssl
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Literal
from urllib.parse import urlsplit

import httpx
from sqlalchemy import delete, select, update

from passerby.liveness.models import MAX_REASON, Incident, LivenessCheck
from passerby.net import NotPublic, public_address, resolve
from passerby.projects.models import Project, Site, StatusEnum

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from sqlalchemy import Select
    from sqlalchemy.ext.asyncio import AsyncSession

# Each watched site is checked this often (passerby.worker's schedule).
CHECK_EVERY = timedelta(minutes=5)
# A failed check is the first of two in a row when it's this recent: the
# previous round's, not one from before the site was last watched.
IN_A_ROW = 2 * CHECK_EVERY
# Checks are deleted after this long: enough for 30 days' availability.
CHECKS_KEPT = timedelta(days=30)
# What a site gets to answer, in seconds.
TIMEOUT = 10
HTTPS_PORT = 443
# How long after an incident began it is told again, while it lasts.
REMINDERS = (timedelta(hours=24), timedelta(hours=48))


@dataclass(frozen=True)
class Probe:
    """What one request to a site found."""

    ok: bool
    status: int | None = None
    response_ms: int | None = None
    reason: str = ""
    cert_expires_at: datetime | None = None


@dataclass(frozen=True)
class Change:
    """An incident this round opened, closed, or told again (REMINDERS)."""

    site: Site
    incident: Incident
    event: Literal["down", "still-down", "up"]


def failure(error: httpx.HTTPError) -> str:
    """Why a request got no answer, in a few words."""
    if isinstance(error, httpx.TimeoutException):
        return f"no answer within {TIMEOUT} s"
    return (str(error) or type(error).__name__)[:MAX_REASON]


async def cert_expiry(
    url: str, resolver: Callable[[str], Awaitable[list[str]]] = resolve
) -> datetime | None:
    """When the TLS certificate of an https address expires; None over http,
    or when it can't be read (the request itself says why). From the public
    address the name resolves to, as the request was sent (passerby.net)."""
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        return None
    try:
        address = await public_address(url, resolver)
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(
                address,
                parts.port or HTTPS_PORT,
                ssl=ssl.create_default_context(),
                server_hostname=parts.hostname,
            ),
            TIMEOUT,
        )
    except (OSError, NotPublic):  # ssl.SSLError and TimeoutError are OSErrors
        return None
    cert = writer.get_extra_info("peercert")
    writer.close()
    if not cert:
        return None
    return datetime.fromtimestamp(ssl.cert_time_to_seconds(cert["notAfter"]), UTC)


async def probe(client: httpx.AsyncClient, url: str) -> Probe:
    """Request a site's address: up if it answers below 400."""
    started = time.monotonic()
    try:
        response = await client.get(url)
    except httpx.HTTPError as e:
        return Probe(ok=False, reason=failure(e))
    ok = response.status_code < httpx.codes.BAD_REQUEST
    return Probe(
        ok=ok,
        status=response.status_code,
        response_ms=round((time.monotonic() - started) * 1000),
        reason=""
        if ok
        else f"HTTP {response.status_code} {response.reason_phrase}"[:MAX_REASON],
        cert_expires_at=await cert_expiry(url),
    )


def reminder_due(incident: Incident, now: datetime) -> bool:
    """Whether an incident, still open, is to be told again."""
    sent = incident.reminders
    return sent < len(REMINDERS) and now - incident.started_at >= REMINDERS[sent]


def monitored_sites() -> Select[tuple[Site]]:
    """The sites the worker checks: monitored, not archived, in an active
    project."""
    return (
        select(Site)
        .join(Project)
        .where(
            Site.liveness_url != "",
            Site.archived_at.is_(None),
            Project.status == StatusEnum.ACTIVE,
        )
    )


async def check_sites(
    db: AsyncSession, client: httpx.AsyncClient, now: datetime
) -> list[Change]:
    """Check every watched site of the active projects, all at once; record
    what each answered, and the incidents opened or closed. An incident of a
    site no longer checked ends, unannounced. Checks older than CHECKS_KEPT go.

    The sites and their projects are locked against deletion until the
    commit. A project's deletion (web.routes.projects.delete_project) that
    comes second waits for the round's checks; a round that comes second
    waits for the deletion, then leaves the project's sites out."""
    sites = list(await db.scalars(monitored_sites().with_for_update(key_share=True)))
    await db.execute(
        update(Incident)
        .where(
            Incident.ended_at.is_(None),
            Incident.site_id.not_in([site.id for site in sites]),
        )
        .values(ended_at=now)
    )
    probes = await asyncio.gather(*(probe(client, s.liveness_url) for s in sites))
    changes = []
    for site, found in zip(sites, probes, strict=True):
        incident = await db.scalar(
            select(Incident).where(
                Incident.site_id == site.id, Incident.ended_at.is_(None)
            )
        )
        if incident is not None and found.ok:
            incident.ended_at = now
            changes.append(Change(site, incident, "up"))
        elif incident is not None:
            if reminder_due(incident, now):
                incident.reminders += 1
                changes.append(Change(site, incident, "still-down"))
        elif not found.ok:
            last = await db.scalar(
                select(LivenessCheck)
                .where(
                    LivenessCheck.site_id == site.id,
                    LivenessCheck.checked_at >= now - IN_A_ROW,
                )
                .order_by(LivenessCheck.checked_at.desc())
                .limit(1)
            )
            if last is not None and not last.ok:  # the second failure in a row
                incident = Incident(
                    site_id=site.id, started_at=last.checked_at, reason=found.reason
                )
                db.add(incident)
                changes.append(Change(site, incident, "down"))
        db.add(
            LivenessCheck(
                site_id=site.id,
                checked_at=now,
                ok=found.ok,
                status=found.status,
                response_ms=found.response_ms,
                reason=found.reason,
                cert_expires_at=found.cert_expires_at,
            )
        )
    await db.execute(
        delete(LivenessCheck).where(LivenessCheck.checked_at < now - CHECKS_KEPT)
    )
    return changes
