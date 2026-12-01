"""The key-value store on the database, which the rate limits count in."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from passerby.db import StoreEntry, utcnow
from passerby.housekeeping.retention import purge
from passerby.web.stores import DatabaseStore

pytestmark = pytest.mark.anyio


@pytest.fixture
def stores(db_session):
    sessions = async_sessionmaker(db_session.bind, expire_on_commit=False)

    async def get_sessions():
        return sessions

    return DatabaseStore(get_sessions, "hits"), DatabaseStore(get_sessions, "other")


async def test_set_get_delete(stores) -> None:
    hits, other = stores

    await hits.set("a", "1")
    await hits.set("a", b"2")  # replaced
    await other.set("a", "3")  # another namespace

    assert await hits.get("a") == b"2"
    assert await other.get("a") == b"3"
    assert await hits.get("b") is None
    await hits.delete("a")
    assert not await hits.exists("a")
    assert await other.exists("a")


async def test_delete_all_of_a_namespace(stores) -> None:
    hits, other = stores
    await hits.set("a", "1")
    await other.set("a", "2")

    await hits.delete_all()

    assert await hits.get("a") is None
    assert await other.get("a") == b"2"


async def test_expiry(db_session, stores) -> None:
    hits, _ = stores
    await hits.set("a", "1", expires_in=60)
    await hits.set("b", "2", expires_in=timedelta(minutes=1))
    await hits.set("c", "3")  # for good

    assert await hits.expires_in("a") in range(58, 61)
    assert await hits.expires_in("c") is None
    await hits.get("b", renew_for=3600)
    assert await hits.expires_in("b") in range(3501, 3601)

    # A minute later, "a" has expired: read as missing, deleted by the purge.
    await db_session.execute(
        update(StoreEntry)
        .where(StoreEntry.key == "hits:a")
        .values(expires_at=utcnow() - timedelta(seconds=1))
    )
    await db_session.commit()
    assert await hits.get("a") is None
    await purge(db_session, utcnow(), excluded_days=30)
    await db_session.commit()
    keys = await db_session.scalars(select(StoreEntry.key).order_by(StoreEntry.key))
    assert list(keys) == ["hits:b", "hits:c"]
    assert await db_session.scalar(select(func.count()).select_from(StoreEntry)) == 2
