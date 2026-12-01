"""Unit tests for the route guards. (Who may read or change a project is
checked against a database, in the end-to-end tests.)"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

import pytest
from litestar import Request, get
from litestar.exceptions import (
    NotAuthorizedException,
    PermissionDeniedException,
)

from passerby.accounts.models import User
from passerby.accounts.roles import Role
from passerby.web.auth.guards import (
    auth_guard,
    require_user,
    staff_guard,
    superuser_guard,
)

if TYPE_CHECKING:
    from litestar.types import HTTPScope

pytestmark = pytest.mark.anyio


def make_user(*, is_staff: bool = False, is_superuser: bool = False) -> User:
    roles = (Role.ADMINISTRATOR,) if is_superuser else (Role.STAFF,) if is_staff else ()
    return User.new("u@example.com", "u", roles=roles)


def connection(user: User | None = None) -> Request:
    """The guards only read the user off the connection scope: the rest of
    an HTTP scope is left out."""
    return Request(cast("HTTPScope", {"type": "http", "user": user}))


@get("/")
async def page() -> None:
    """A route for the guards to protect: they don't look at it."""


class TestRequireUser:
    async def test_returns_the_authenticated_user(self) -> None:
        user = make_user()

        assert require_user(connection(user)) is user

    async def test_rejects_anonymous(self) -> None:
        with pytest.raises(NotAuthorizedException):
            require_user(connection())


class TestGuards:
    async def test_auth_guard_admits_any_user(self) -> None:
        await auth_guard(connection(make_user()), page)

    @pytest.mark.parametrize("guard", [auth_guard, staff_guard, superuser_guard])
    async def test_every_guard_rejects_anonymous(self, guard) -> None:
        with pytest.raises(NotAuthorizedException):
            await guard(connection(), page)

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
        await guard(connection(make_user(**flags)), page)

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
            await guard(connection(make_user(**flags)), page)
