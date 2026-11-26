"""Deleting data past its retention period.

Runs once a day, with the first hit that needs a new daily salt (see
ingest.py), or on demand with `abilian-analytics purge`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any, cast

from neozen.storage.sqlalchemy.models import Invitation, InvitationGrant
from neozen.storage.sqlalchemy.purge import purge_expired
from sqlalchemy import delete, select

from app.db import StoreEntry
from app.projects.models import Project, UnclaimedHost
from app.tracking.models import Event, Visit

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy import CursorResult, Delete
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.tracking.ingest import Hit, Ingestor, Outcome

# Hostnames that stopped sending hits are forgotten after this long.
UNCLAIMED_HOST_RETENTION = timedelta(days=30)


@dataclass(frozen=True)
class Purged:
    visits: int
    events: int
    unclaimed_hosts: int


async def _delete(db: AsyncSession, stmt: Delete) -> int:
    """Run a DELETE and return how many rows it removed."""
    # ken: a DELETE yields a CursorResult, but execute() is typed as Result.
    result = cast("CursorResult[Any]", await db.execute(stmt))
    return result.rowcount


async def _delete_visits(db: AsyncSession, *where: Any) -> tuple[int, int]:
    """Delete the matching visits and their events; return both counts."""
    visit_ids = select(Visit.id).where(*where)
    events = await _delete(db, delete(Event).where(Event.visit_id.in_(visit_ids)))
    visits = await _delete(db, delete(Visit).where(*where))
    return visits, events


async def purge(db: AsyncSession, now: datetime, excluded_days: int) -> Purged:
    """Delete excluded visits older than `excluded_days`, each project's
    visits older than its retention period, stale unclaimed hostnames,
    expired store entries, and what expired in NeoZen's tables."""
    visits, events = await _delete_visits(
        db,
        Visit.excluded_reason.is_not(None),
        Visit.started_at < now - timedelta(days=excluded_days),
    )

    for project in await db.scalars(select(Project)):
        if project.retention_days is None:  # keeps everything
            continue
        v, e = await _delete_visits(
            db,
            Visit.project_id == project.id,
            Visit.started_at < now - timedelta(days=project.retention_days),
        )
        visits, events = visits + v, events + e

    hosts = await _delete(
        db,
        delete(UnclaimedHost).where(
            UnclaimedHost.last_seen_at < now - UNCLAIMED_HOST_RETENTION
        ),
    )
    # The rate limits' counts, a minute old.
    await db.execute(delete(StoreEntry).where(StoreEntry.expires_at < now))
    # Sessions, and sign-ins through the identity provider nobody finished.
    await purge_expired(db, now)
    # Invitations, and the addresses they went to, whatever became of them:
    # NeoZen keeps them for its console, which we don't run.
    over = select(Invitation.id).where(Invitation.expires_at < now)
    await db.execute(
        delete(InvitationGrant).where(InvitationGrant.invitation_id.in_(over))
    )
    await db.execute(delete(Invitation).where(Invitation.expires_at < now))
    return Purged(visits, events, hosts)


async def record(ingestor: Ingestor, hit: Hit, now: datetime) -> Outcome:
    """Record a hit. The day's first also runs the daily housekeeping, which
    tracking leaves to its callers."""
    outcome = await ingestor.record(hit, now)
    if ingestor.new_day:
        await purge(ingestor.db, now, ingestor.settings.excluded_retention_days)
    return outcome
