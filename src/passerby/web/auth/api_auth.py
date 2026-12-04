"""API authentication for Litestar using Bearer tokens or session cookies."""

from __future__ import annotations

from typing import TYPE_CHECKING

from litestar.exceptions import NotAuthorizedException, PermissionDeniedException
from sqlalchemy.ext.asyncio import AsyncSession

from passerby.accounts.tokens import Tokens, writes

if TYPE_CHECKING:
    from litestar.connection import ASGIConnection
    from litestar.handlers import BaseRouteHandler

    from passerby.accounts.models import User


def get_bearer_token(connection: ASGIConnection) -> str | None:
    """Extract Bearer token from Authorization header."""
    scheme, _, token = connection.headers.get("authorization", "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" else None


async def api_auth_guard(connection: ASGIConnection, _: BaseRouteHandler) -> None:
    """Guard that requires valid authentication.

    Accepts either:
    - Authorization header with format: Bearer <api_token>
    - Valid session cookie (for browser access)
    """
    # First try Bearer token
    token = get_bearer_token(connection)
    if token is not None:
        user = await _get_user_from_token(connection, token)
        if user is None:
            raise NotAuthorizedException(detail="Invalid API token")
        connection.scope["user"] = user
        return

    # Fall back to session cookie (set by AuthMiddleware)
    user = connection.scope.get("user")
    if user is not None:
        return

    raise NotAuthorizedException(
        detail="Authentication required. Use Bearer token or login via browser."
    )


async def api_write_guard(connection: ASGIConnection, _: BaseRouteHandler) -> None:
    """Guard of the API's writes: a bearer token that writes, and nothing
    else. A browser's session writes through the app's own pages."""
    token = get_bearer_token(connection)
    found = await (await _tokens(connection)).user_of(token) if token else None
    if found is None:
        raise NotAuthorizedException(detail="A bearer token that writes is required")
    user, api_token = found
    if not writes(api_token):
        raise PermissionDeniedException(
            detail="This token only reads: issue one that writes"
        )
    connection.scope["user"] = user


async def _get_user_from_token(connection: ASGIConnection, token: str) -> User | None:
    found = await (await _tokens(connection)).user_of(token)
    return found[0] if found else None


async def _tokens(connection: ASGIConnection) -> Tokens:
    """The tokens, in the request's database session: Dishka's middleware
    puts the request container on the connection's state."""
    container = connection.state.dishka_container
    return Tokens(await container.get(AsyncSession))
