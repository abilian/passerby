"""Re-running the classification rules on stored visits."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from passerby.filtering.models import (
    BlockedCountry,
    ExcludedReason,
    HostingNetwork,
    SpamReferrer,
)
from passerby.housekeeping.reapply import reapply_rules
from passerby.projects.models import Project, Site
from passerby.tracking.models import Event, Visit
from tests.b_integration.conftest import NOW

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.anyio

RESIDENTIAL = 3215  # Orange: a home network
# From the range set aside for documentation: on no list.
NEWLY_LISTED, UNLISTED = 64500, 64501


async def state(db: AsyncSession, visit: Visit) -> tuple:
    await db.refresh(visit)
    excluded = await db.scalar(select(Event.excluded).where(Event.visit_id == visit.id))
    return visit.excluded_reason, excluded


async def project_of(db: AsyncSession, site: Site) -> list[Project]:
    return [await db.get_one(Project, site.project_id)]


async def test_lists_and_settings_changes_are_applied(db_session, world) -> None:
    """A network now listed, one tagged before but listed no more, a blocked
    country, a spam referrer: each moves; a bot's tag stays (user agents
    aren't stored)."""
    site = await world.site(await world.project(blocked_countries="CN"))
    now_hosting = await world.visit(site, asn=NEWLY_LISTED)
    no_longer_hosting = await world.visit(
        site, asn=UNLISTED, excluded=ExcludedReason.DATACENTER
    )
    blocked = await world.visit(site, country="CN")
    spam = await world.visit(site, referrer_host="0-0.fr")
    bot = await world.visit(site, excluded=ExcludedReason.BOT_UA)
    counted = await world.visit(site)
    db_session.add(HostingNetwork(asn=NEWLY_LISTED, org="A new host"))

    changes = await reapply_rules(db_session, await project_of(db_session, site))

    assert changes == {
        (None, ExcludedReason.DATACENTER): 1,
        (ExcludedReason.DATACENTER, None): 1,
        (None, ExcludedReason.COUNTRY): 1,
        (None, ExcludedReason.REFERRER_SPAM): 1,
    }
    assert await state(db_session, now_hosting) == (ExcludedReason.DATACENTER, True)
    assert await state(db_session, no_longer_hosting) == (None, False)
    assert await state(db_session, blocked) == (ExcludedReason.COUNTRY, True)
    assert await state(db_session, spam) == (ExcludedReason.REFERRER_SPAM, True)
    assert await state(db_session, bot) == (ExcludedReason.BOT_UA, True)
    assert await state(db_session, counted) == (None, False)


async def test_country_and_referrer_spam(db_session, world) -> None:
    site = await world.site(await world.project(blocked_countries="CN"))
    blocked = await world.visit(site, country="CN")
    spam = await world.visit(site, referrer_host="sub.0-0.fr")
    counted = await world.visit(site, referrer_host="google.com")

    await reapply_rules(db_session, await project_of(db_session, site))

    assert await state(db_session, blocked) == (ExcludedReason.COUNTRY, True)
    assert await state(db_session, spam) == (ExcludedReason.REFERRER_SPAM, True)
    assert await state(db_session, counted) == (None, False)


async def test_since(db_session, world) -> None:
    site = await world.site(await world.project(blocked_countries="CN"))
    old = await world.visit(site, NOW - timedelta(days=30), country="CN")
    recent = await world.visit(site, NOW - timedelta(days=1), country="CN")

    await reapply_rules(
        db_session, await project_of(db_session, site), NOW - timedelta(days=7)
    )

    assert (await state(db_session, old))[0] is None
    assert (await state(db_session, recent))[0] is ExcludedReason.COUNTRY


async def test_nothing_to_change(db_session, world) -> None:
    site = await world.site(await world.project())
    await world.visit(site)

    assert await reapply_rules(db_session, await project_of(db_session, site)) == {}


async def test_the_networks_added_on_the_instance_and_by_the_project(
    db_session, world
) -> None:
    site = await world.site(await world.project())
    added_here, own = 200651, 56655
    on_the_instance = await world.visit(site, asn=added_here)
    on_the_project = await world.visit(site, asn=own)
    counted = await world.visit(site)
    db_session.add(HostingNetwork(asn=added_here, org="FlokiNET"))
    [project] = await project_of(db_session, site)
    project.excluded_asns = str(own)

    changes = await reapply_rules(db_session, [project])

    assert changes == {(None, ExcludedReason.DATACENTER): 2}
    assert await state(db_session, on_the_instance) == (ExcludedReason.DATACENTER, True)
    assert await state(db_session, on_the_project) == (ExcludedReason.DATACENTER, True)
    assert await state(db_session, counted) == (None, False)


async def test_the_instances_blocked_countries_and_spam_domains(
    db_session, world
) -> None:
    site = await world.site(await world.project())
    chinese = await world.visit(site, country="CN")
    spam = await world.visit(site, referrer_host="news.spam.example")
    counted = await world.visit(site)
    db_session.add_all([BlockedCountry(code="CN"), SpamReferrer(domain="spam.example")])

    changes = await reapply_rules(db_session, await project_of(db_session, site))

    assert changes == {
        (None, ExcludedReason.COUNTRY): 1,
        (None, ExcludedReason.REFERRER_SPAM): 1,
    }
    assert await state(db_session, chinese) == (ExcludedReason.COUNTRY, True)
    assert await state(db_session, spam) == (ExcludedReason.REFERRER_SPAM, True)
    assert await state(db_session, counted) == (None, False)
