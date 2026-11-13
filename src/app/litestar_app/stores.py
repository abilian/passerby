"""Litestar's key-value store, on the app's database: the rate limits count
there, so that every worker sees the same counts. In memory, each worker
would count on its own."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

from litestar.stores.base import Store
from sqlalchemy import delete, select
from sqlalchemy.dialects import postgresql, sqlite

from app.models.store import StoreEntry
from app.utils import utcnow

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    Sessions = Callable[[], Awaitable[async_sessionmaker[AsyncSession]]]


def _duration(seconds: int | timedelta) -> timedelta:
    return seconds if isinstance(seconds, timedelta) else timedelta(seconds=seconds)


class DatabaseStore(Store):
    """One namespace of the store. Each call is a transaction of its own,
    apart from the request's. Expired entries read as missing; the daily
    purge deletes them."""

    def __init__(self, sessions: Sessions, namespace: str) -> None:
        self.sessions = sessions  # the app's, once its container exists
        self.prefix = f"{namespace}:"

    async def set(
        self, key: str, value: str | bytes, expires_in: int | timedelta | None = None
    ) -> None:
        data = value.encode() if isinstance(value, str) else value
        expires_at = utcnow() + _duration(expires_in) if expires_in else None
        async with (await self.sessions()).begin() as db:
            dialect = db.bind.dialect.name
            insert = postgresql.insert if dialect == "postgresql" else sqlite.insert
            stmt = insert(StoreEntry).values(
                key=self.prefix + key, value=data, expires_at=expires_at
            )
            await db.execute(
                stmt.on_conflict_do_update(
                    index_elements=[StoreEntry.key],
                    set_={"value": data, "expires_at": expires_at},
                )
            )

    async def get(
        self, key: str, renew_for: int | timedelta | None = None
    ) -> bytes | None:
        now = utcnow()
        async with (await self.sessions()).begin() as db:
            entry = await db.scalar(
                select(StoreEntry).where(StoreEntry.key == self.prefix + key)
            )
            if entry is None or (entry.expires_at and entry.expires_at <= now):
                return None
            if renew_for and entry.expires_at:
                entry.expires_at = now + _duration(renew_for)
            return entry.value

    async def delete(self, key: str) -> None:
        async with (await self.sessions()).begin() as db:
            await db.execute(
                delete(StoreEntry).where(StoreEntry.key == self.prefix + key)
            )

    async def delete_all(self) -> None:
        async with (await self.sessions()).begin() as db:
            await db.execute(
                delete(StoreEntry).where(StoreEntry.key.startswith(self.prefix))
            )

    async def exists(self, key: str) -> bool:
        return await self.get(key) is not None

    async def expires_in(self, key: str) -> int | None:
        async with (await self.sessions()).begin() as db:
            expires_at = await db.scalar(
                select(StoreEntry.expires_at).where(StoreEntry.key == self.prefix + key)
            )
        if expires_at is None:
            return None
        return max(0, int((expires_at - utcnow()).total_seconds()))
