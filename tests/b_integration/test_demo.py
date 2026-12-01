"""The demo's made-up traffic, recorded through ingest."""

from __future__ import annotations

import random
from datetime import timedelta
from ipaddress import ip_address
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import func, select

from passerby.accounts.models import User, user_with_email
from passerby.accounts.users import personal_organization
from passerby.config import Settings
from passerby.demo import traffic
from passerby.demo.sites import PROJECTS
from passerby.demo.traffic import (
    OWNER_EMAIL,
    SHARE_TOKEN,
    DemoError,
    Places,
    address,
    live,
    seed,
    tick,
)
from passerby.liveness.models import Incident
from passerby.projects.models import Project
from passerby.sharing.models import ShareLink
from passerby.tracking.geoip import GeoInfo
from passerby.tracking.models import Visit
from tests.b_integration.conftest import NOW

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

SETTINGS = Settings(
    DATABASE_URL="sqlite://",
    PUBLIC_URL="https://demo.example.org",
    DEBUG=True,
)


def rng(seed: int) -> random.Random:
    return random.Random(seed)  # noqa: S311 - made-up visits: nothing secret


def test_a_made_up_address_is_where_it_says() -> None:
    ip = address("FR", 3215, rng(1))
    assert Places().lookup(ip) == GeoInfo("FR", 3215, "Orange")
    assert Places().lookup(ip_address("203.0.113.7")) == GeoInfo()


async def owner(db: AsyncSession) -> User:
    user = User.new("demo@example.com", "demo")
    db.add(user)
    await db.flush()
    await personal_organization(db, user)
    return user


@pytest.mark.anyio
async def test_seed_makes_the_projects_with_their_history(
    db_session: AsyncSession,
) -> None:
    user = await owner(db_session)

    visits = await seed(db_session, SETTINGS, user, NOW, 1, rng(1))

    names = set(await db_session.scalars(select(Project.name)))
    assert names == {project.name for project in PROJECTS}
    assert await db_session.scalar(select(func.count(Visit.id))) == visits > 0
    excluded = select(func.count(Visit.id)).where(Visit.excluded_reason.is_not(None))
    assert 0 < (await db_session.execute(excluded)).scalar_one() < visits
    link = await db_session.scalar(select(ShareLink))
    assert link is not None
    assert link.token == SHARE_TOKEN
    assert await db_session.scalar(select(func.count(Incident.id))) == 1
    with pytest.raises(DemoError):
        await seed(db_session, SETTINGS, user, NOW, 1, rng(1))


@pytest.mark.anyio
async def test_a_fill_cut_short_picks_up_where_it_stopped(
    db_session: AsyncSession,
) -> None:
    user = await owner(db_session)
    await seed(db_session, SETTINGS, user, NOW - timedelta(days=1), 1, rng(1))
    await db_session.rollback()  # stopped before the share link
    before = await db_session.scalar(select(func.count(Visit.id)))
    last = await db_session.scalar(select(func.max(Visit.last_seen_at)))
    later = select(func.count(Visit.id)).where(Visit.started_at > last)

    added = await seed(db_session, SETTINGS, user, NOW, 2, rng(2))

    assert before
    assert added
    assert await db_session.scalar(later) == added
    assert await db_session.scalar(select(func.count(Visit.id))) == before + added
    assert await db_session.scalar(select(func.count(Project.id))) == len(PROJECTS)
    assert await db_session.scalar(select(ShareLink.token)) == SHARE_TOKEN


@pytest.mark.anyio
async def test_live_visits_have_ended_when_they_are_recorded(
    db_session: AsyncSession,
) -> None:
    await seed(db_session, SETTINGS, await owner(db_session), NOW, 1, rng(1))
    before = (await db_session.execute(select(func.count(Visit.id)))).scalar_one()
    generator = rng(2)

    added = 0
    for minute in range(1, 31):
        added += await live(
            db_session, SETTINGS, NOW + timedelta(minutes=minute), generator
        )

    assert added > 0
    assert await db_session.scalar(select(func.count(Visit.id))) == before + added
    latest = await db_session.scalar(select(func.max(Visit.last_seen_at)))
    assert latest is not None
    assert latest.replace(tzinfo=NOW.tzinfo) <= NOW + timedelta(minutes=30)


@pytest.mark.anyio
async def test_a_demo_instance_fills_in_then_goes_on(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(traffic, "DAYS", 1)

    seeded = await tick(db_session, SETTINGS, NOW, rng(1))
    owner = await db_session.scalar(user_with_email(OWNER_EMAIL))
    later = await tick(db_session, SETTINGS, NOW + timedelta(minutes=1), rng(2))

    assert seeded > 0
    assert await db_session.scalar(select(func.count(Visit.id))) == seeded + later
    assert owner is not None
    assert not owner.has_password
