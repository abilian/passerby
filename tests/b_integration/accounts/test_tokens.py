"""API tokens: NeoZen's, one per account at a time."""

from __future__ import annotations

from datetime import timedelta

import pytest
from neozen.core.api_tokens import hash_api_token
from neozen.core.organizations import APPLICATION

from passerby.accounts.tokens import PREFIX, Tokens, writes
from passerby.accounts.users import create_user
from passerby.db import utcnow

pytestmark = pytest.mark.anyio


@pytest.fixture
async def user(db_session):
    return await create_user(db_session, "ann@example.com", "a-long-password")


async def test_a_token_opens_the_api_to_its_account(db_session, user) -> None:
    tokens = Tokens(db_session)

    secret = await tokens.issue(user, days=30, writes=False, by=APPLICATION)

    found = await tokens.user_of(secret)
    assert found is not None
    opened, token = found
    assert opened is user
    assert secret.startswith(PREFIX)
    assert token.token_hash == hash_api_token(secret)  # the secret isn't kept
    assert not writes(token)
    current = await tokens.current(user)
    assert current is not None
    assert current.expires_at is not None
    left = current.expires_at - utcnow()
    assert timedelta(days=29) < left <= timedelta(days=30)


async def test_a_new_token_replaces_the_old(db_session, user) -> None:
    tokens = Tokens(db_session)
    old = await tokens.issue(user, days=30, writes=False, by=APPLICATION)

    new = await tokens.issue(user, days=30, writes=True, by=user.subject_id)

    assert await tokens.user_of(old) is None
    found = await tokens.user_of(new)
    current = await tokens.current(user)
    assert found is not None
    assert current is not None
    assert current.writes


async def test_a_revoked_token(db_session, user) -> None:
    tokens = Tokens(db_session)
    secret = await tokens.issue(user, days=30, writes=False, by=APPLICATION)

    await tokens.revoke(user)

    assert await tokens.user_of(secret) is None
    assert await tokens.current(user) is None


async def test_a_deactivated_account(db_session, user) -> None:
    tokens = Tokens(db_session)
    secret = await tokens.issue(user, days=30, writes=False, by=APPLICATION)

    user.is_active = False

    assert await tokens.user_of(secret) is None
