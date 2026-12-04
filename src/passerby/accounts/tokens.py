"""API tokens: NeoZen's, in the caller's database session. An account has
one at a time, as the account page offers it, that reads the reports or
writes too (imports history, adds notes)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from neozen.core.api_tokens import ApiTokenError, token_scopes
from neozen.storage.sqlalchemy.factories import api_token_service
from sqlalchemy import select

from passerby.accounts.models import User, as_utc
from passerby.accounts.roles import Permission
from passerby.db import utcnow

if TYPE_CHECKING:
    from neozen.core.organizations import Actor
    from neozen.storage.sqlalchemy.models import ApiToken
    from sqlalchemy.ext.asyncio import AsyncSession

# What a token's secret starts with, so that it can be told from others.
PREFIX = "pby_"
NAME = "API"


def scopes(*, writes: bool) -> list[str]:
    """A token's scopes: reading, and writing if it writes."""
    return [Permission.READ, Permission.UPDATE] if writes else [Permission.READ]


def writes(token: ApiToken) -> bool:
    return Permission.UPDATE in token_scopes(token)


@dataclass(frozen=True)
class Current:
    """An account's token, as its account page shows it."""

    writes: bool
    expires_at: datetime | None  # those issued here have one


class Tokens:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db
        self._service = api_token_service(db)

    async def issue(self, user: User, *, days: int, writes: bool, by: Actor) -> str:
        """A new token, in place of any other: its secret, shown once."""
        await self._service.revoke_all(user.subject_id, actor_id=by)
        _, secret = await self._service.issue(
            user.subject_id,
            NAME,
            prefix=PREFIX,
            expires_at=utcnow() + timedelta(days=days),
            actor_id=by,
            scopes=scopes(writes=writes),
        )
        return secret

    async def current(self, user: User) -> Current | None:
        """The user's token, if one works."""
        tokens = await self._service.list_tokens(user.subject_id)
        token = max(tokens, key=lambda token: token.created_at, default=None)
        if token is None:
            return None
        expires_at = token.expires_at and as_utc(token.expires_at)
        return Current(writes(token), expires_at)

    async def revoke(self, user: User) -> None:
        await self._service.revoke_all(user.subject_id, actor_id=user.subject_id)

    async def user_of(self, secret: str) -> tuple[User, ApiToken] | None:
        """The active account a secret opens the API to, with its token; None
        if unknown, revoked or expired, or the account is deactivated."""
        try:
            token = await self._service.validate(secret)
        except ApiTokenError:
            return None
        user = await self._db.scalar(
            select(User).where(User.subject_id == token.subject_id)
        )
        return (user, token) if user is not None and user.is_active else None
