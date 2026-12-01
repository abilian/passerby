"""E2E tests for Litestar authentication routes.

These tests exercise the full HTTP request/response cycle for authentication.
"""

from __future__ import annotations

import secrets

import pytest
from litestar.testing import AsyncTestClient

from passerby.accounts.models import User
from passerby.demo.traffic import OWNER_EMAIL, sign_in_path
from tests.c_e2e.conftest import E2ETestSettings, add_user, create_test_app


@pytest.mark.anyio
class TestAuthRoutes:
    """Test authentication routes via HTTP."""

    async def test_login_form_returns_html(self, litestar_app) -> None:
        """Verify login form endpoint returns HTML."""
        async with AsyncTestClient(app=litestar_app) as client:
            response = await client.get("/auth/login")

            assert response.status_code == 200
            assert "text/html" in response.headers["content-type"]
            assert "<form" in response.text
            assert "email" in response.text
            assert "password" in response.text

    async def test_login_with_invalid_credentials(self, litestar_app) -> None:
        """Verify login fails with invalid credentials."""
        async with AsyncTestClient(app=litestar_app) as client:
            response = await client.post(
                "/auth/login",
                data={"email": "nonexistent@example.com", "password": "wrong"},
            )

            # Returns HTML login form with error message
            assert response.status_code == 401
            assert "text/html" in response.headers["content-type"]
            assert "Invalid email or password" in response.text

    async def test_me_requires_auth(self, litestar_app) -> None:
        """Verify /me endpoint requires authentication."""
        async with AsyncTestClient(app=litestar_app) as client:
            response = await client.get("/api/v1/me")

            # Should return 401 Unauthorized
            assert response.status_code == 401

    async def test_logout_clears_cookie(self, litestar_app) -> None:
        """Verify logout clears session cookie and redirects."""
        async with AsyncTestClient(app=litestar_app) as client:
            response = await client.post("/auth/logout", follow_redirects=False)

            # Should redirect to home page
            assert response.status_code == 302
            assert response.headers.get("location") == "/"


@pytest.mark.anyio
class TestAuthGuards:
    """Test authentication guards via HTTP."""

    async def test_protected_route_without_auth(self, litestar_app) -> None:
        """Verify protected route rejects unauthenticated requests."""
        async with AsyncTestClient(app=litestar_app) as client:
            response = await client.get("/api/v1/me")

            assert response.status_code == 401

    async def test_protected_route_with_invalid_session(self, litestar_app) -> None:
        """Verify protected route rejects invalid session."""
        async with AsyncTestClient(
            app=litestar_app,
            cookies={"aa_session": "invalid_session_cookie"},
        ) as client:
            response = await client.get("/api/v1/me")

            assert response.status_code == 401


@pytest.mark.anyio
async def test_home_sends_the_signed_in_to_the_overview(
    litestar_app, owner_cookies
) -> None:
    async with AsyncTestClient(app=litestar_app) as client:
        visitor = await client.get("/")
    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        signed_in = await client.get("/", follow_redirects=False)

    assert visitor.status_code == 200
    assert "Sign in" in visitor.text
    assert signed_in.status_code in {301, 302, 303, 307}
    assert signed_in.headers["location"] == "/dashboard/"


@pytest.mark.anyio
async def test_no_demo_in_production(db_session) -> None:
    """In development (DEBUG), the home page links to the demo page."""
    production = create_test_app(
        E2ETestSettings(debug=False, secret_key=secrets.token_urlsafe(32))
    )
    development = create_test_app(E2ETestSettings())

    async with AsyncTestClient(app=production) as client:
        home, demo = await client.get("/"), await client.get("/demo/")
    async with AsyncTestClient(app=development) as client:
        dev_home, dev_demo = await client.get("/"), await client.get("/demo/")

    assert "/demo/" not in home.text
    assert demo.status_code == 404
    assert 'href="/demo/"' in dev_home.text
    assert dev_demo.status_code == 200


@pytest.mark.anyio
async def test_a_demo_instance_signs_its_owner_in_by_link(db_session) -> None:
    add_user(db_session, User.new(OWNER_EMAIL, "demo"))
    demo = E2ETestSettings(DEMO=True)
    link = sign_in_path(demo)

    async with AsyncTestClient(app=create_test_app(demo)) as client:
        wrong = await client.get(f"{link}0")
        signed_in = await client.get(link, follow_redirects=False)
        dashboard = await client.get("/dashboard/", follow_redirects=False)
    async with AsyncTestClient(app=create_test_app(E2ETestSettings())) as client:
        not_a_demo = await client.get(link)

    assert wrong.status_code == 404
    assert signed_in.headers["location"] == "/dashboard/"
    assert dashboard.status_code == 200
    assert not_a_demo.status_code == 404
