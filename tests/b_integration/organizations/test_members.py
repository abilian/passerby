"""What two people do at once with an organization's invitations."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from passerby.accounts.roles import MemberRole
from passerby.accounts.users import create_user
from passerby.config import Settings
from passerby.organizations.members import Members, MembersError

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine

pytestmark = pytest.mark.anyio

SETTINGS = Settings(DATABASE_URL="sqlite://", DEBUG=True)
TO = "new@example.com"


async def test_an_invitation_sent_again_while_it_is_withdrawn(
    engine: AsyncEngine,
) -> None:
    """It is withdrawn: the link just sent opens nothing."""
    session = async_sessionmaker(engine, expire_on_commit=False)
    async with session() as db:
        members = Members(db, SETTINGS)
        owner = await create_user(db, "ann@example.com", "a-long-password")
        (found,) = await members.organizations_of(owner)
        await members.invite(found, TO, MemberRole.VIEWER, by=owner)
        (sent,) = await members.invitations(found)
        await db.commit()

    async with session() as sending, session() as withdrawing:
        # Not committed yet, so the organization is locked.
        token = await Members(sending, SETTINGS).invite(
            found, TO, MemberRole.EDITOR, by=owner
        )
        withdrawal = asyncio.create_task(
            Members(withdrawing, SETTINGS).withdraw(found, sent.id, by=owner)
        )
        waiting = not (await asyncio.wait([withdrawal], timeout=0.5))[0]
        await sending.commit()
        await withdrawal
        await withdrawing.commit()

    # On SQLite, any writer waits for the first: the lock shows on PostgreSQL.
    assert waiting or engine.dialect.name != "postgresql"
    async with session() as db:
        members = Members(db, SETTINGS)
        assert await members.invitations(found) == []
        with pytest.raises(MembersError):
            await members.offer(token)
