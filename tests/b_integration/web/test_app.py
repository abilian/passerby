"""Integration tests for application assembly."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

import pytest

if TYPE_CHECKING:
    from litestar.types import HTTPScope


@pytest.mark.anyio
@pytest.mark.parametrize(("debug", "shown"), [("true", True), ("false", False)])
async def test_pagebar_in_development_only(
    monkeypatch: pytest.MonkeyPatch, debug: str, shown: bool
) -> None:
    from litestar.testing import AsyncTestClient

    from passerby.config import get_settings
    from passerby.web.main import create_app

    monkeypatch.setenv("DEBUG", debug)
    monkeypatch.setenv("SECRET_KEY", "x" * 40)
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    get_settings.cache_clear()
    try:
        async with AsyncTestClient(app=create_app()) as client:
            page = await client.get("/auth/login")
            script = await client.get("/t.js")
    finally:
        get_settings.cache_clear()

    assert ('class="pagebar' in page.text) is shown
    assert "pagebar" not in script.text


@pytest.mark.parametrize(
    ("debug", "superuser", "shown"),
    [
        (True, None, True),
        (False, None, False),
        (False, False, False),
        (False, True, True),
    ],
)
def test_pagebar_for_administrators_in_production(
    debug: bool, superuser: bool | None, shown: bool
) -> None:
    from passerby.accounts.models import User
    from passerby.accounts.roles import Role
    from passerby.web.main import _pagebar_wanted

    user = (
        None
        if superuser is None
        else User.new(
            "a@example.com", "a", roles=(Role.ADMINISTRATOR,) if superuser else ()
        )
    )
    # Only what the function reads of an HTTP scope.
    page = cast("HTTPScope", {"path": "/dashboard/", "user": user})
    tracker = cast("HTTPScope", {"path": "/t.js", "user": user})

    assert _pagebar_wanted(page, debug=debug) is shown
    assert not _pagebar_wanted(tracker, debug=debug)


def test_only_the_app_sets_an_after_request_hook(litestar_app) -> None:
    """Litestar runs the closest layer's hook alone: a controller or route
    setting its own would silently turn off the commit (transactions.py)."""
    elsewhere = [
        (route.path, layer)
        for route in litestar_app.routes
        for handler in getattr(route, "route_handlers", ())
        for layer in handler.ownership_layers
        if layer is not litestar_app and getattr(layer, "after_request", None)
    ]

    assert litestar_app.after_request is not None
    assert elsewhere == []
