"""The session cookie: an account's session (app.accounts.sessions), as
the browser holds it."""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.web.security import get_client_ip

if TYPE_CHECKING:
    from litestar import Request, Response
    from litestar.connection import ASGIConnection

    from app.accounts.models import User
    from app.accounts.sessions import Sessions
    from app.config import Settings


class SessionManager:
    """Signing in and out of the web pages, in the request's database
    session: the session row commits with the request's work."""

    def __init__(self, settings: Settings, sessions: Sessions) -> None:
        self._sessions = sessions
        self._max_age = settings.auth_session_timeout
        self.cookie_name = settings.auth_cookie_name
        self._secure_cookie = not settings.debug

    async def sign_in(self, request: Request, response: Response, user: User) -> None:
        """A new session for the user, as a cookie on the response."""
        token = await self._sessions.begin(
            user,
            ip_address=str(ip) if (ip := get_client_ip(request)) else None,
            user_agent=request.headers.get("user-agent"),
        )
        response.set_cookie(
            key=self.cookie_name,
            value=token,
            max_age=self._max_age,
            path="/",
            httponly=True,
            samesite="lax",
            secure=self._secure_cookie,  # plain HTTP in development
        )

    async def sign_out(self, request: Request, response: Response) -> None:
        """End the request's session, and drop its cookie."""
        if token := request.cookies.get(self.cookie_name):
            await self._sessions.end(token)
        response.delete_cookie(key=self.cookie_name, path="/")

    async def user_of(self, connection: ASGIConnection) -> User | None:
        """The account the request's cookie signs in, or None."""
        token = connection.cookies.get(self.cookie_name)
        return await self._sessions.user_of(token) if token else None
