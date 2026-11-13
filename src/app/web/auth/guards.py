"""Route guards for authentication and authorization."""

from __future__ import annotations

from typing import TYPE_CHECKING

from litestar.exceptions import (
    NotAuthorizedException,
    NotFoundException,
    PermissionDeniedException,
)
from sqlalchemy import select

from app.sharing.models import ProjectViewer

if TYPE_CHECKING:
    from uuid import UUID

    from litestar.connection import ASGIConnection
    from litestar.handlers import BaseRouteHandler

    from app.accounts.models import User
    from app.projects.models import Project
    from app.web.repositories import AsyncProjectRepository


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


async def get_owned_project(
    project_repo: AsyncProjectRepository,
    project_id: UUID,
    user: User,
) -> Project:
    """Load a project and verify the user owns it.

    Raises:
        NotFoundException: If no project has this ID, or the user may not
            even read it (which says nothing of whether it exists)
        PermissionDeniedException: If the user only reads the project
    """
    project = await get_readable_project(project_repo, project_id, user)
    if project.owner_id != user.id:
        raise PermissionDeniedException(detail="Only the project's owner can do this")
    return project


async def get_readable_project(
    project_repo: AsyncProjectRepository,
    project_id: UUID,
    user: User,
) -> Project:
    """Load a project its owner, or one of its viewers, may read.

    Raises:
        NotFoundException: If no project has this ID, or the user may not
            read it: another account's project isn't confirmed to exist
    """
    project = await project_repo.get_one_or_none(id=project_id)
    if project is None:
        raise NotFoundException(detail="Project not found")
    if project.owner_id != user.id and not await project_repo.session.scalar(
        select(ProjectViewer.id).where(
            ProjectViewer.project_id == project.id, ProjectViewer.user_id == user.id
        )
    ):
        raise NotFoundException(detail="Project not found")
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
    if not user.is_staff:  # administrators are staff (User's constraint)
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
