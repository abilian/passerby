"""E2E tests for complete login flow.

These tests validate the full authentication cycle:
1. Access login page
2. Submit credentials
3. Get redirected to dashboard with session cookie
4. Access protected routes with valid session
5. Logout and lose access
"""

from __future__ import annotations

import pytest
from litestar.testing import AsyncTestClient

from passerby.accounts.models import User
from tests.c_e2e.conftest import E2ETestSettings, add_user, create_test_app, signed_in


def extract_cookie(response, cookie_name: str = "aa_session") -> tuple[str, str]:
    """Extract cookie name and value from Set-Cookie header."""
    set_cookie = response.headers.get("set-cookie", "")
    cookie_parts = set_cookie.split(";")[0]
    name, value = cookie_parts.split("=", 1)
    # Strip quotes if present (browsers sometimes add them)
    value = value.strip('"')
    return name, value


@pytest.fixture
def test_user(db_session) -> User:
    """Create a test user in the database."""
    return add_user(db_session, User.new("test@example.com", "testuser", "testpass123"))


@pytest.mark.anyio
class TestLoginFlow:
    """Test complete login flow end-to-end."""

    async def test_login_page_accessible(self, litestar_app) -> None:
        """Verify login page is accessible without authentication."""
        async with AsyncTestClient(app=litestar_app) as client:
            response = await client.get("/auth/login")

            assert response.status_code == 200
            assert "text/html" in response.headers["content-type"]
            # Should contain a login form
            assert "<form" in response.text
            assert 'action="/auth/login"' in response.text
            assert 'type="email"' in response.text
            assert 'type="password"' in response.text

    async def test_login_with_valid_credentials(self, litestar_app, test_user) -> None:
        """Verify login with valid credentials sets cookie and redirects."""
        async with AsyncTestClient(app=litestar_app) as client:
            response = await client.post(
                "/auth/login",
                data={"email": "test@example.com", "password": "testpass123"},
                follow_redirects=False,
            )

            # Should redirect to dashboard
            assert response.status_code == 302
            assert response.headers.get("location") == "/dashboard/"

            # Should set session cookie
            set_cookie = response.headers.get("set-cookie", "")
            assert "aa_session=" in set_cookie
            assert "path=/" in set_cookie.lower()

    async def test_the_emails_case_doesnt_matter(self, litestar_app, test_user) -> None:
        async with AsyncTestClient(app=litestar_app) as client:
            response = await client.post(
                "/auth/login",
                data={"email": " Test@Example.COM ", "password": "testpass123"},
                follow_redirects=False,
            )

        assert response.headers.get("location") == "/dashboard/"

    async def test_login_with_invalid_email(self, litestar_app) -> None:
        """Verify login fails with non-existent email."""
        async with AsyncTestClient(app=litestar_app) as client:
            response = await client.post(
                "/auth/login",
                data={"email": "nobody@example.com", "password": "anypass"},
            )

            assert response.status_code == 401
            assert "Invalid email or password" in response.text

    async def test_login_with_wrong_password(self, litestar_app, test_user) -> None:
        """Verify login fails with wrong password."""
        async with AsyncTestClient(app=litestar_app) as client:
            response = await client.post(
                "/auth/login",
                data={"email": "test@example.com", "password": "wrongpass"},
            )

            assert response.status_code == 401
            assert "Invalid email or password" in response.text

    async def test_login_with_inactive_user(self, litestar_app, db_session) -> None:
        """Login fails for an inactive user, as with a wrong password: the
        answer doesn't tell the account exists."""
        user = User.new("inactive@example.com", "inactive", "testpass123")
        user.is_active = False
        add_user(db_session, user)

        async with AsyncTestClient(app=litestar_app) as client:
            response = await client.post(
                "/auth/login",
                data={"email": "inactive@example.com", "password": "testpass123"},
            )

            assert response.status_code == 401
            assert "Invalid email or password" in response.text

    async def test_dashboard_accessible_after_login(
        self, litestar_app, test_user
    ) -> None:
        """Verify dashboard is accessible after successful login."""
        async with AsyncTestClient(app=litestar_app) as client:
            # Login
            login_response = await client.post(
                "/auth/login",
                data={"email": "test@example.com", "password": "testpass123"},
                follow_redirects=False,
            )
            assert login_response.status_code == 302

            # Extract session cookie and set on client
            cookie_name, cookie_value = extract_cookie(login_response)
            client.cookies.set(cookie_name, cookie_value)

            # Access dashboard with cookie
            dashboard_response = await client.get("/dashboard/")

            # Should be accessible (not 401)
            assert dashboard_response.status_code == 200

    async def test_me_endpoint_returns_user_info(self, litestar_app, test_user) -> None:
        """Verify /api/v1/me returns user info after login."""
        async with AsyncTestClient(app=litestar_app) as client:
            # Login
            login_response = await client.post(
                "/auth/login",
                data={"email": "test@example.com", "password": "testpass123"},
                follow_redirects=False,
            )

            # Extract session cookie and set on client
            cookie_name, cookie_value = extract_cookie(login_response)
            client.cookies.set(cookie_name, cookie_value)

            # Access /api/v1/me with cookie
            me_response = await client.get("/api/v1/me")

            assert me_response.status_code == 200
            data = me_response.json()
            assert data["email"] == "test@example.com"
            assert data["username"] == "testuser"

    async def test_logout_clears_session(self, litestar_app, test_user) -> None:
        """Verify logout clears session and redirects."""
        async with AsyncTestClient(app=litestar_app) as client:
            # Login first
            login_response = await client.post(
                "/auth/login",
                data={"email": "test@example.com", "password": "testpass123"},
                follow_redirects=False,
            )
            cookie_name, cookie_value = extract_cookie(login_response)
            client.cookies.set(cookie_name, cookie_value)

            # Logout
            logout_response = await client.post(
                "/auth/logout",
                follow_redirects=False,
            )

            assert logout_response.status_code == 302
            assert logout_response.headers.get("location") == "/"

            # Cleared with the attributes it was set with, so that it replaces it.
            logout_cookie = logout_response.headers.get("set-cookie", "").lower()
            set_cookie = login_response.headers.get("set-cookie", "").lower()
            assert "aa_session=" in logout_cookie
            assert "max-age=0" in logout_cookie
            for attribute in ("path=/", "httponly", "samesite=lax"):
                assert attribute in set_cookie
                assert attribute in logout_cookie

    async def test_protected_route_after_logout(self, litestar_app, test_user) -> None:
        """Verify protected routes are inaccessible after logout."""
        async with AsyncTestClient(app=litestar_app) as client:
            # Login
            login_response = await client.post(
                "/auth/login",
                data={"email": "test@example.com", "password": "testpass123"},
                follow_redirects=False,
            )
            cookie_name, cookie_value = extract_cookie(login_response)
            client.cookies.set(cookie_name, cookie_value)

            # Verify dashboard works
            dash_response = await client.get("/dashboard/")
            assert dash_response.status_code == 200

            await client.post("/auth/logout", follow_redirects=False)
            # The old cookie, kept by someone who copied it: its session
            # has ended, in the database.
            client.cookies.set(cookie_name, cookie_value)
            after = await client.get("/dashboard/")

        assert after.status_code == 401


@pytest.mark.anyio
class TestSessionValidation:
    """Test session cookie validation."""

    async def test_invalid_cookie_rejected(self, litestar_app) -> None:
        """Verify invalid session cookie is rejected."""
        async with AsyncTestClient(app=litestar_app) as client:
            client.cookies.set("aa_session", "invalid_garbage_cookie")
            response = await client.get("/dashboard/")

            assert response.status_code == 401

    async def test_tampered_cookie_rejected(
        self, litestar_app, db_session, test_user, test_settings
    ) -> None:
        """Verify tampered session cookie is rejected."""
        valid_cookie = signed_in(db_session, test_user, test_settings)["aa_session"]

        # Alter a character inside the ciphertext
        tampered = valid_cookie[:40] + "A" + valid_cookie[41:]
        if tampered == valid_cookie:
            tampered = valid_cookie[:40] + "B" + valid_cookie[41:]

        async with AsyncTestClient(app=litestar_app) as client:
            client.cookies.set("aa_session", tampered)
            response = await client.get("/dashboard/")

            assert response.status_code == 401

    async def test_valid_programmatic_session(
        self, litestar_app, db_session, test_user, test_settings
    ) -> None:
        """Verify programmatically created session works."""
        cookie = signed_in(db_session, test_user, test_settings)["aa_session"]

        async with AsyncTestClient(app=litestar_app) as client:
            client.cookies.set("aa_session", cookie)
            response = await client.get("/dashboard/")

            assert response.status_code == 200


@pytest.mark.anyio
async def test_a_pbkdf2_password_no_longer_signs_in(litestar_app, db_session) -> None:
    """Hashes from before 2026-09-14 that no sign-in upgraded since: an
    administrator resets those passwords."""
    import hashlib
    import os

    salt = os.urandom(32)
    key = hashlib.pbkdf2_hmac("sha256", b"legacy-password", salt, 100000)
    user = User.new("legacy@example.com", "legacy")
    user.subject.hashed_password = f"{salt.hex()}${key.hex()}"
    add_user(db_session, user)

    async with AsyncTestClient(app=litestar_app) as client:
        response = await client.post(
            "/auth/login",
            data={"email": "legacy@example.com", "password": "legacy-password"},
        )

    assert response.status_code == 401


@pytest.mark.anyio
class TestTimezone:
    async def test_browser_timezone_is_saved(
        self, litestar_app, db_session, owner, owner_cookies
    ) -> None:
        async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
            response = await client.post(
                "/auth/timezone", json={"timezone": "Europe/Paris"}
            )

        assert response.status_code == 204
        db_session.expire_all()
        assert db_session.get_one(User, owner.id).timezone == "Europe/Paris"

    async def test_unknown_timezone_is_rejected(
        self, litestar_app, owner_cookies
    ) -> None:
        async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
            response = await client.post(
                "/auth/timezone", json={"timezone": "Mars/Olympus"}
            )

        assert response.status_code == 400

    async def test_requires_login(self, litestar_app) -> None:
        async with AsyncTestClient(app=litestar_app) as client:
            response = await client.post("/auth/timezone", json={"timezone": "UTC"})

        assert response.status_code == 401


@pytest.mark.anyio
async def test_in_production_the_cookie_is_secure_both_ways(test_user) -> None:
    """Set and cleared over HTTPS only: the attribute that development
    mode leaves out, which every other test runs in."""
    # Copied, not validated: the test's key is a placeholder, refused outside
    # development mode.
    settings = E2ETestSettings().model_copy(update={"debug": False})
    app = create_test_app(settings)
    async with AsyncTestClient(app=app) as client:
        login = await client.post(
            "/auth/login",
            data={"email": "test@example.com", "password": "testpass123"},
            follow_redirects=False,
        )
        client.cookies.set(*extract_cookie(login))
        logout = await client.post("/auth/logout", follow_redirects=False)

    for response in (login, logout):
        assert "secure" in response.headers.get("set-cookie", "").lower()
