"""Deleting data past its retention period, on a real database."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
from neozen.storage.sqlalchemy.models import (
    Invitation,
    InvitationGrant,
    OAuthState,
    Session,
)
from sqlalchemy import func, select, update

from passerby.accounts.models import User
from passerby.accounts.roles import MemberRole
from passerby.config import Settings
from passerby.filtering.models import ExcludedReason
from passerby.housekeeping.retention import purge
from passerby.organizations.members import Members
from passerby.projects.models import UnclaimedHost
from passerby.tracking.models import Event, Visit
from tests.b_integration.conftest import NOW

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.anyio


async def remaining(db: AsyncSession) -> tuple[int, int]:
    visits = await db.scalar(select(func.count()).select_from(Visit))
    events = await db.scalar(select(func.count()).select_from(Event))
    return visits or 0, events or 0


async def test_excluded_visits_go_after_their_delay(db_session, world) -> None:
    site = await world.site(await world.project())
    await world.visit(site, NOW - timedelta(days=31), excluded=ExcludedReason.BOT_UA)
    kept = await world.visit(
        site, NOW - timedelta(days=29), excluded=ExcludedReason.BOT_UA
    )

    purged = await purge(db_session, NOW, excluded_days=30)

    assert (purged.visits, purged.events) == (1, 1)
    assert await db_session.scalar(select(Visit.id)) == kept.id
    assert await remaining(db_session) == (1, 1)


async def test_counted_visits_are_kept_without_a_retention(db_session, world) -> None:
    site = await world.site(await world.project())
    await world.visit(site, NOW - timedelta(days=3650))

    await purge(db_session, NOW, excluded_days=30)

    assert await remaining(db_session) == (1, 1)


async def test_project_retention(db_session, world) -> None:
    short = await world.site(await world.project(retention_days=90))
    forever = await world.site(await world.project())
    await world.visit(short, NOW - timedelta(days=91))
    recent = await world.visit(short, NOW - timedelta(days=89))
    kept = await world.visit(forever, NOW - timedelta(days=91))

    purged = await purge(db_session, NOW, excluded_days=30)

    assert purged.visits == 1
    assert set(await db_session.scalars(select(Visit.id))) == {recent.id, kept.id}
    assert await remaining(db_session) == (2, 2)


async def test_stale_unclaimed_hosts(db_session, world) -> None:
    db_session.add_all(
        [
            UnclaimedHost(
                hostname="old.example.com", hits=1, last_seen_at=NOW - timedelta(31)
            ),
            UnclaimedHost(
                hostname="new.example.com", hits=1, last_seen_at=NOW - timedelta(1)
            ),
        ]
    )
    await db_session.flush()

    purged = await purge(db_session, NOW, excluded_days=30)

    assert purged.unclaimed_hosts == 1
    hostnames = list(await db_session.scalars(select(UnclaimedHost.hostname)))
    assert hostnames == ["new.example.com"]


async def test_expired_sessions_and_sign_ins_go(db_session) -> None:
    user = User.new("ada@example.com", "ada")
    db_session.add(user)
    await db_session.flush()
    for name, expires_at in [
        ("old", NOW - timedelta(minutes=1)),
        ("new", NOW + timedelta(minutes=1)),
    ]:
        db_session.add_all(
            [
                Session(
                    token_hash=name,
                    subject_id=user.subject_id,
                    created_at=NOW,
                    expires_at=expires_at,
                    last_activity_at=NOW,
                ),
                OAuthState(
                    state=name,
                    code_verifier="v",
                    redirect_uri="https://stats.example.com/",
                    provider_id="oidc",
                    expires_at=expires_at,
                ),
            ]
        )
    await db_session.flush()

    await purge(db_session, NOW, excluded_days=30)

    assert list(await db_session.scalars(select(Session.token_hash))) == ["new"]
    assert list(await db_session.scalars(select(OAuthState.state))) == ["new"]


async def test_expired_invitations_go(world, db_session) -> None:
    """With what they give, and the address they were sent to."""
    await world.project()
    settings = Settings(DATABASE_URL="sqlite://", DEBUG=True)
    members = Members(db_session, settings)
    [own] = await members.organizations_of(world.user)
    for name in ("old", "new"):
        await members.invite(
            own, f"{name}@example.com", MemberRole.VIEWER, by=world.user
        )
    await db_session.execute(
        update(Invitation)
        .where(Invitation.email == "old@example.com")
        .values(expires_at=NOW - timedelta(minutes=1))
    )

    await purge(db_session, NOW, excluded_days=30)

    assert list(await db_session.scalars(select(Invitation.email))) == [
        "new@example.com"
    ]
    grants = select(func.count()).select_from(InvitationGrant)
    assert await db_session.scalar(grants) == 1
