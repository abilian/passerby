"""One transaction per request, committed once its handler has succeeded.

The request's session comes from Dishka, whose request container closes
only after the response has been sent, and never sees the errors Litestar
turns into responses. Committing there reported a failed commit as a
success the browser had already received, and saved what a failed request
had written. So the commit happens in an `after_request` hook instead:
after the handler returned, before anything is sent, and inside Litestar's
error handling, so a failed commit becomes an error page. A request that
failed isn't committed: closing its session rolls it back.
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import TYPE_CHECKING

from litestar.status_codes import HTTP_200_OK, HTTP_400_BAD_REQUEST
from sqlalchemy.ext.asyncio import AsyncSession

if TYPE_CHECKING:
    from litestar import Response
    from litestar.types import ASGIApp, Receive, Scope, Send

# The ASGI scope of the request being handled: `after_request` hooks only
# receive the response.
CURRENT_SCOPE: ContextVar[Scope] = ContextVar("current_scope")


class RequestScopeMiddleware:
    """Keeps the request's scope in CURRENT_SCOPE while it is handled."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        token = CURRENT_SCOPE.set(scope)
        try:
            await self.app(scope, receive, send)
        finally:
            CURRENT_SCOPE.reset(token)


async def commit_on_success(response: Response) -> Response:
    """Commit the request's session if its handler succeeded (a 4xx page,
    such as a form's errors, is not a success). No status means the
    handler's default: a success."""
    if (response.status_code or HTTP_200_OK) < HTTP_400_BAD_REQUEST:
        container = CURRENT_SCOPE.get()["state"]["dishka_container"]
        session = await container.get(AsyncSession)
        await session.commit()
    return response
