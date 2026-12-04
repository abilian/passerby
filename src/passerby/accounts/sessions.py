"""Sign-in sessions: NeoZen's, as rows in the database, in the caller's
own database session (the request's, or the command line's), so that they
commit, or not, with the rest of its work."""

from __future__ import annotations

from contextlib import suppress
from datetime import timedelta
from typing import TYPE_CHECKING

from neozen.core.session import stamp_holds, subject_stamp
from neozen.core.session.service import SessionError, SessionNotFoundError
from neozen.storage.sqlalchemy.factories import session_service
from sqlalchemy import select

from passerby.accounts.models import User

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from passerby.config import Settings


class Sessions:
    """Beginning, reading and ending accounts' sessions. A token is what the
    browser's cookie holds; the database keeps its hash."""

    def __init__(self, db: AsyncSession, settings: Settings) -> None:
        self._db = db
        self._service = session_service(
            db,
            settings.secret_key,
            lifetime=timedelta(seconds=settings.auth_session_timeout),
        )

    async def begin(
        self,
        user: User,
        *,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> str:
        """A new session for the user: its token. It stands for the password
        the user was loaded with, which the sign-in checked."""
        return await self._service.create_session(
            user.subject_id,
            ip_address=ip_address,
            user_agent=user_agent,
            password_stamp=subject_stamp(user.subject),
        )

    async def user_of(self, token: str) -> User | None:
        """The active account a token signs in, or None: unknown, expired or
        ended, the account deactivated, or its password changed since the
        sign-in (one that checked the old password while it changed, whose
        session outlived the others' end). Reading a session writes
        nothing (no sliding expiry), so a page view costs no write."""
        try:
            session = await self._service.validate_session(token, update_activity=False)
        except SessionError:
            return None
        user = await self._db.scalar(
            select(User).where(User.subject_id == session.subject_id)
        )
        if user is None or not user.is_active or not stamp_holds(session, user.subject):
            return None
        return user

    async def end(self, token: str) -> None:
        """End one session (signing out). An unknown one is already over."""
        with suppress(SessionNotFoundError):
            await self._service.revoke_session_by_token(token)

    async def end_all(self, user: User) -> int:
        """End every session of the user: after a password change, a
        reset, or "sign out everywhere". How many were ended."""
        return await self._service.revoke_all_sessions(user.subject_id)
