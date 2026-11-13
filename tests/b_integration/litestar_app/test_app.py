"""Integration tests for application assembly."""

from __future__ import annotations

import pytest


@pytest.mark.anyio
class TestLitestarApp:
    """Test Litestar application boot and DI container."""

    async def test_app_boots(self, litestar_app) -> None:
        """Verify Litestar app boots without errors."""
        assert litestar_app is not None

    async def test_app_has_dishka_container(self, litestar_app) -> None:
        """Verify Dishka container is attached to app."""
        assert hasattr(litestar_app.state, "dishka_container")


@pytest.mark.anyio
@pytest.mark.parametrize(("debug", "shown"), [("true", True), ("false", False)])
async def test_pagebar_in_development_only(
    monkeypatch: pytest.MonkeyPatch, debug: str, shown: bool
) -> None:
    from litestar.testing import AsyncTestClient

    from app.litestar_app.config import get_settings
    from app.litestar_app.main import create_app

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
