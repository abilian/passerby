"""Unit tests for the route guards. (Who may read or change a project is
checked against a database, in the end-to-end tests.)"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from litestar.exceptions import (
    NotAuthorizedException,
    PermissionDeniedException,
)

from app.litestar_app.auth.guards import (
    auth_guard,
    require_user,
    staff_guard,
    superuser_guard,
)
from app.models.auth import User

pytestmark = pytest.mark.anyio


def make_user(*, is_staff: bool = False, is_superuser: bool = False) -> User:
    user = User(
        username="u",
        email="u@example.com",
        is_staff=is_staff,
        is_superuser=is_superuser,
    )
    user.id = uuid4()
    return user


def connection(user: User | None = None) -> SimpleNamespace:
    """The guards only read the user off the connection scope."""
    return SimpleNamespace(scope={} if user is None else {"user": user})


class TestRequireUser:
    async def test_returns_the_authenticated_user(self) -> None:
        user = make_user()

        assert require_user(connection(user)) is user

    async def test_rejects_anonymous(self) -> None:
        with pytest.raises(NotAuthorizedException):
            require_user(connection())


class TestGuards:
    async def test_auth_guard_admits_any_user(self) -> None:
        await auth_guard(connection(make_user()), None)

    @pytest.mark.parametrize("guard", [auth_guard, staff_guard, superuser_guard])
    async def test_every_guard_rejects_anonymous(self, guard) -> None:
        with pytest.raises(NotAuthorizedException):
            await guard(connection(), None)

    @pytest.mark.parametrize(
        ("guard", "flags"),
        [
            (staff_guard, {"is_staff": True}),
            # Administrators are staff too (the database sees to it).
            (staff_guard, {"is_staff": True, "is_superuser": True}),
            (superuser_guard, {"is_staff": True, "is_superuser": True}),
        ],
    )
    async def test_admitted(self, guard, flags: dict) -> None:
        await guard(connection(make_user(**flags)), None)

    @pytest.mark.parametrize(
        ("guard", "flags"),
        [
            (staff_guard, {}),
            (superuser_guard, {}),
            (superuser_guard, {"is_staff": True}),
        ],
    )
    async def test_rejected(self, guard, flags: dict) -> None:
        with pytest.raises(PermissionDeniedException):
            await guard(connection(make_user(**flags)), None)
