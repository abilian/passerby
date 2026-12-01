"""Route guards for authentication and authorization."""

from __future__ import annotations

from typing import TYPE_CHECKING

from litestar.exceptions import (
    NotAuthorizedException,
    NotFoundException,
    PermissionDeniedException,
)

from passerby.accounts.roles import Permission

if TYPE_CHECKING:
    from uuid import UUID

    from litestar.connection import ASGIConnection
    from litestar.handlers import BaseRouteHandler

    from passerby.accounts.models import User
    from passerby.organizations.access import Access
    from passerby.projects.models import Project


def get_current_user(connection: ASGIConnection) -> User | None:
    """Get the current authenticated user from the connection."""
    return connection.scope.get("user")


def require_user(connection: ASGIConnection) -> User:
    """Get current user or raise NotAuthorizedException.

    Use this in routes protected by auth_guard to get the user
    with proper type safety (returns User, not User | None).

    Args:
        connection: The ASGI connection (Request)

    Returns:
        The authenticated User

    Raises:
        NotAuthorizedException: If user is not authenticated
    """
    user = get_current_user(connection)
    if user is None:
        raise NotAuthorizedException(detail="Authentication required")
    return user


async def get_project(
    access: Access, project_id: UUID, user: User, permission: Permission
) -> Project:
    """Load a project the user may do this with.

    Raises:
        NotFoundException: If no project has this ID, or the user may not
            even read it: a project that isn't theirs isn't confirmed to exist
        PermissionDeniedException: If they read it, and may do no more
    """
    project = await access.project(project_id)
    if project is None or not await access.may(user, Permission.READ, project):
        raise NotFoundException(detail="Project not found")
    if not await access.may(user, permission, project):
        raise PermissionDeniedException(detail="Your role doesn't allow this")
    return project


async def auth_guard(connection: ASGIConnection, _: BaseRouteHandler) -> None:
    """Guard that requires authentication.

    Raises NotAuthorizedException if user is not authenticated.
    """
    user = get_current_user(connection)
    if user is None:
        raise NotAuthorizedException(detail="Authentication required")


async def staff_guard(connection: ASGIConnection, _: BaseRouteHandler) -> None:
    """Guard that requires staff status.

    Raises NotAuthorizedException if not authenticated,
    or PermissionDeniedException if not staff.
    """
    user = get_current_user(connection)
    if user is None:
        raise NotAuthorizedException(detail="Authentication required")
    if not user.is_staff:  # administrators are staff (User.is_staff)
        raise PermissionDeniedException(detail="Staff access required")


async def superuser_guard(connection: ASGIConnection, _: BaseRouteHandler) -> None:
    """Guard that requires superuser status.

    Raises NotAuthorizedException if not authenticated,
    or PermissionDeniedException if not superuser.
    """
    user = get_current_user(connection)
    if user is None:
        raise NotAuthorizedException(detail="Authentication required")
    if not user.is_superuser:
        raise PermissionDeniedException(detail="Superuser access required")
