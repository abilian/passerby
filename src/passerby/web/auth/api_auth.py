"""API authentication for Litestar using Bearer tokens or session cookies."""

from __future__ import annotations

from typing import TYPE_CHECKING

from litestar.exceptions import NotAuthorizedException, PermissionDeniedException

from passerby.accounts.models import hash_api_token
from passerby.db import utcnow
from passerby.web.repositories import AsyncUserRepository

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
    user = await _get_user_from_token(connection, token) if token else None
    if user is None:
        raise NotAuthorizedException(detail="A bearer token that writes is required")
    if not user.api_token_writes:
        raise PermissionDeniedException(
            detail="This token only reads: issue one that writes"
        )
    connection.scope["user"] = user


async def _get_user_from_token(connection: ASGIConnection, token: str) -> User | None:
    """Look up a user by API token hash, or None if the token is not usable."""
    # Dishka's middleware puts the request container on the connection state,
    # so the guard shares the request's session rather than opening its own.
    container = connection.state.dishka_container
    user_repo = await container.get(AsyncUserRepository)

    user = await user_repo.get_one_or_none(api_token_hash=hash_api_token(token))
    if user is None or not user.is_active:
        return None

    if user.api_token_expires_at is not None and utcnow() > user.api_token_expires_at:
        return None

    return user
