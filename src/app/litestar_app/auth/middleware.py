"""Authentication middleware for Litestar."""

from __future__ import annotations

from typing import TYPE_CHECKING

from litestar.connection import ASGIConnection

from app.litestar_app.repositories import AsyncUserRepository
from app.litestar_app.ui import STATIC_URL

from .session import SessionManager

if TYPE_CHECKING:
    from dishka import AsyncContainer
    from litestar.types import ASGIApp, Receive, Scope, Send

    from app.models.auth import User


class AuthMiddleware:
    """Middleware that loads user from session cookie.

    Sets `scope["user"]` to the authenticated User or None. Litestar takes
    middleware by its shape (MiddlewareProtocol): not inheriting from the
    protocol keeps `app` an instance attribute for type checkers.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Static files need no user; loading one would cost a query each.
        if scope["type"] != "http" or scope["path"].startswith(f"{STATIC_URL}/"):
            await self.app(scope, receive, send)
            return

        # The request's own container (Dishka's middleware runs first): the
        # user is loaded in the request's session, so handlers can change it.
        container = scope["state"]["dishka_container"]
        session_manager = await container.get(SessionManager)
        scope["user"] = await self._get_user_from_session(
            scope, container, session_manager
        )
        await self.app(scope, receive, send)

    async def _get_user_from_session(
        self,
        scope: Scope,
        container: AsyncContainer,
        session_manager: SessionManager,
    ) -> User | None:
        """Extract and validate user from session cookie."""
        session_cookie = ASGIConnection(scope).cookies.get(session_manager.cookie_name)

        if not session_cookie:
            return None

        # Validate session
        session_data = session_manager.validate_session(session_cookie)
        if not session_data:
            return None

        # Load user from database
        user_repo = await container.get(AsyncUserRepository)
        user = await user_repo.get_one_or_none(id=session_data.user_id)

        # Deactivated, or signed out everywhere since this session began.
        if user and (
            not user.is_active or not user.accepts_session(session_data.created_at)
        ):
            return None

        return user
