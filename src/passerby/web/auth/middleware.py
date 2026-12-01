"""Authentication middleware for Litestar."""

from __future__ import annotations

from typing import TYPE_CHECKING

from litestar.connection import ASGIConnection

from passerby.web.ui import STATIC_URL

from .session import SessionManager

if TYPE_CHECKING:
    from litestar.types import ASGIApp, Receive, Scope, Send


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
        scope["user"] = await session_manager.user_of(ASGIConnection(scope))
        await self.app(scope, receive, send)
