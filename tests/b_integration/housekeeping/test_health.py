"""The health page's readings of the database."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from passerby.housekeeping.health import instance_facts, last_hit
from tests.b_integration.conftest import NOW

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from tests.b_integration.conftest import World

pytestmark = pytest.mark.anyio


async def test_the_last_hit_is_the_newest_across_projects(world: World) -> None:
    older = await world.site(await world.project("A"))
    newer = await world.site(await world.project("B"))
    await world.visit(older, NOW - timedelta(days=2), duration=timedelta(hours=1))
    await world.visit(newer, NOW - timedelta(days=3), duration=timedelta(days=2))
    await world.project("C")  # no visit

    assert await last_hit(world.db) == NOW - timedelta(days=1)


async def test_no_hit_yet(db_session: AsyncSession) -> None:
    assert await last_hit(db_session) is None


async def test_the_facts_count_what_the_instance_holds(world: World) -> None:
    site = await world.site(await world.project())
    await world.visit(site, NOW, "/", "/pricing")

    facts = dict(await instance_facts(world.db))

    assert (facts["Projects"], facts["Visits"], facts["Page views and events"]) == (
        "1",
        "1",
        "2",
    )
    assert facts["Unclaimed hostnames"] == "0"
