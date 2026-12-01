"""Re-run the classification rules on stored visits.

After a rule's data changes (the hosting or referrer-spam list, a
project's blocked countries or networks), past visits can be classified
again. Only the rules whose inputs are stored can be re-run: network,
country and entry referrer. Visits tagged by the other rules (bot user agents,
headless browsers) are left as they are: their user agent isn't kept.
"""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING

from sqlalchemy import or_, select, update

from passerby.filtering.models import ExcludedReason
from passerby.filtering.rules import (
    STORED_INPUT_REASONS,
    InstanceRules,
    ProjectRules,
    classify_stored,
    instance_rules,
)
from passerby.tracking.models import Event, Visit

if TYPE_CHECKING:
    from datetime import datetime
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession

    from passerby.projects.models import Project

CHUNK = 500  # ids per UPDATE ... WHERE id IN (...)

Change = tuple[ExcludedReason | None, ExcludedReason | None]


async def reapply_rules(
    db: AsyncSession, projects: list[Project], since: datetime | None = None
) -> Counter[Change]:
    """Reclassify the projects' visits started since `since` (all if None).

    Returns how many visits moved from one reason (or none) to another.
    Visits and their events are updated together.
    """
    changes: Counter[Change] = Counter()
    rules = await instance_rules(db)
    for project in projects:
        moved = await _reclassify(db, project, since, rules)
        for (old, new), visit_ids in moved.items():
            changes[old, new] += len(visit_ids)
            await _update(db, visit_ids, new)
    return changes


async def _reclassify(
    db: AsyncSession, project: Project, since: datetime | None, rules: InstanceRules
) -> dict[Change, list[UUID]]:
    visits = select(Visit.id, Visit.asn, Visit.country, Visit.excluded_reason).where(
        Visit.project_id == project.id,
        or_(
            Visit.excluded_reason.is_(None),
            Visit.excluded_reason.in_(STORED_INPUT_REASONS),
        ),
    )
    if since is not None:
        visits = visits.where(Visit.started_at >= since)
    entry_referrers = await _entry_referrers(db, project, since)

    own = ProjectRules.of(project)
    moved: dict[Change, list[UUID]] = {}
    for visit_id, asn, country, old in await db.execute(visits):
        referrer = entry_referrers.get(visit_id, "")
        new = classify_stored(asn, country, referrer, own, rules)
        if new != old:
            moved.setdefault((old, new), []).append(visit_id)
    return moved


async def _entry_referrers(
    db: AsyncSession, project: Project, since: datetime | None
) -> dict[UUID, str]:
    """Each visit's first referrer domain.

    ponytail: the first page view *with* a referrer, not the first page
    view: a visit whose entry page had none but a later one did is judged
    on the later one. Spam referrers land on the entry page anyway.
    """
    events = (
        select(Event.visit_id, Event.referrer_host)
        .where(Event.project_id == project.id, Event.referrer_host != "")
        .order_by(Event.occurred_at.desc())
    )
    if since is not None:
        events = events.where(Event.occurred_at >= since)
    # Ordered latest first, so each visit's earliest referrer wins.
    return dict((await db.execute(events)).tuples().all())


async def _update(
    db: AsyncSession, visit_ids: list[UUID], reason: ExcludedReason | None
) -> None:
    for start in range(0, len(visit_ids), CHUNK):
        chunk = visit_ids[start : start + CHUNK]
        await db.execute(
            update(Visit).where(Visit.id.in_(chunk)).values(excluded_reason=reason)
        )
        await db.execute(
            update(Event)
            .where(Event.visit_id.in_(chunk))
            .values(excluded=reason is not None)
        )
