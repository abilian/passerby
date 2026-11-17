"""Unit tests for Litestar components.

These tests verify individual component behavior without external dependencies.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from ipaddress import ip_address
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast
from uuid import uuid4

import pytest
import user_agents
from pydantic import ValidationError

from app.accounts.models import User
from app.config import Settings
from app.db import utcnow
from app.projects.models import Project, UnclaimedHost
from app.reporting.stats import _as_utc
from app.tracking.ingest import _in_networks, get_device_type, is_dnt_enabled
from app.tracking.models import Event, Visit
from app.web.auth.api_auth import get_bearer_token
from app.web.auth.guards import get_current_user
from app.web.auth.session import SessionData
from app.web.repositories import (
    AsyncEventRepository,
    AsyncProjectRepository,
    AsyncUnclaimedHostRepository,
    AsyncUserRepository,
    AsyncVisitRepository,
)
from app.web.routes.tracker import (
    PIXEL_GIF,
    parse_body,
    parse_language,
    parse_load_time,
    parse_measures,
)
from app.web.security import get_client_ip

if TYPE_CHECKING:
    from litestar import Request


class TestTrackerHelpers:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (120, 120.0),
            (95.5, 95.5),
            (0, None),
            (-5, None),
            (True, None),  # an int to Python
            (float("inf"), None),  # JSON's Infinity parses
            (10**12, None),  # beyond MAX_LOAD_TIME_MS
            ("120", None),
            (None, None),
        ],
    )
    def test_parse_load_time(self, value: object, expected: float | None) -> None:
        assert parse_load_time(value) == expected

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            (b'{"url": "https://a.example/"}', {"url": "https://a.example/"}),
            (b"not json", None),
            (b"[1, 2]", None),
        ],
    )
    def test_parse_body(self, raw: bytes, expected: dict | None) -> None:
        assert parse_body(raw) == expected

    @pytest.mark.parametrize(
        ("value", "expected"),
        [("fr-CA", "fr"), ("EN", "en"), ("haw", "haw"), ("", ""), ("x-klingon", ""),
         ("<script>", ""), (42, "")],
    )  # fmt: skip
    def test_parse_language(self, value: object, expected: str) -> None:
        assert parse_language(value) == expected

    def test_parse_measures(self) -> None:
        sent = parse_measures({"scroll": 62.6, "lcp": 1830, "inp": 0, "cls": 0.08})
        nothing = parse_measures({"scroll": 140, "lcp": 0, "inp": -1, "cls": True})

        assert (sent.scroll, sent.lcp_ms, sent.inp_ms, sent.cls) == (
            63,
            1830.0,
            0.0,
            0.08,
        )
        assert (nothing.scroll, nothing.lcp_ms, nothing.inp_ms, nothing.cls) == (
            None, None, None, None,
        )  # fmt: skip

    def test_pixel_is_a_gif(self) -> None:
        assert PIXEL_GIF.startswith(b"GIF89a")


class TestRepositoryModelBinding:
    """Each repository must be bound to its own model."""

    @pytest.mark.parametrize(
        ("repository", "model"),
        [
            (AsyncUserRepository, User),
            (AsyncProjectRepository, Project),
            (AsyncVisitRepository, Visit),
            (AsyncEventRepository, Event),
            (AsyncUnclaimedHostRepository, UnclaimedHost),
        ],
    )
    def test_repository_model_type(self, repository, model) -> None:
        assert repository.model_type is model


class TestConfigSettings:
    """Test configuration settings."""

    def test_settings_async_database_url_postgresql(self) -> None:
        """Verify PostgreSQL URI conversion to async."""

        # Test the conversion logic directly
        class TestSettings(Settings):
            database_url: str = "postgresql://localhost/test"
            debug: bool = True  # Skip production validation

        settings = TestSettings(_env_file=None)
        assert settings.async_database_url == "postgresql+asyncpg://localhost/test"

    def test_settings_async_database_url_sqlite(self) -> None:
        """Verify a plain SQLite URI gains the async driver."""
        settings = Settings(
            DATABASE_URL="sqlite:///data/db.sqlite3", DEBUG=True, _env_file=None
        )
        assert settings.async_database_url == "sqlite+aiosqlite:///data/db.sqlite3"

    def test_settings_require_database_url(self, monkeypatch) -> None:
        """Without DATABASE_URL the app refuses to start, rather than running
        on a SQLite file inside the deployed tree."""
        monkeypatch.delenv("DATABASE_URL", raising=False)
        with pytest.raises(ValidationError, match="DATABASE_URL"):
            Settings(DEBUG=True, _env_file=None)

    def test_settings_async_database_url_already_async(self) -> None:
        """Verify already async URI is unchanged."""

        class TestSettings(Settings):
            database_url: str = "sqlite+aiosqlite:///test.db"
            debug: bool = True  # Skip production validation

        settings = TestSettings(_env_file=None)
        assert settings.async_database_url == "sqlite+aiosqlite:///test.db"

    def test_settings_visit_timeout(self) -> None:
        settings = Settings(
            DATABASE_URL="sqlite+aiosqlite:///:memory:",
            VISIT_TIMEOUT_MINUTES=10,
            DEBUG=True,
            _env_file=None,
        )
        assert settings.visit_timeout == timedelta(minutes=10)

    def test_settings_defaults(self) -> None:
        """Verify settings have sensible defaults."""

        class TestSettings(Settings):
            database_url: str = "sqlite+aiosqlite:///:memory:"
            debug: bool = True  # Skip production validation

        settings = TestSettings(_env_file=None)
        assert settings.visit_timeout == timedelta(minutes=30)
        assert settings.auth_session_timeout == 86400
        assert settings.auth_cookie_name == "aa_session"


class TestSessionDataClass:
    """Test SessionData dataclass."""

    def test_session_data_to_dict(self) -> None:
        """Verify SessionData serialization."""
        user_id = uuid4()
        now = datetime.now(tz=UTC)
        expires = now + timedelta(hours=1)

        session = SessionData(
            user_id=user_id,
            created_at=now,
            expires_at=expires,
        )

        data = session.to_dict()
        assert data["user_id"] == str(user_id)
        assert data["created_at"] == now.isoformat()
        assert data["expires_at"] == expires.isoformat()

    def test_session_data_from_dict(self) -> None:
        """Verify SessionData deserialization."""
        user_id = uuid4()
        now = datetime.now(tz=UTC)
        expires = now + timedelta(hours=1)

        data = {
            "user_id": str(user_id),
            "created_at": now.isoformat(),
            "expires_at": expires.isoformat(),
        }

        session = SessionData.from_dict(data)
        assert session.user_id == user_id
        assert session.created_at == now
        assert session.expires_at == expires

    def test_session_data_is_expired_false(self) -> None:
        """Verify non-expired session check."""
        now = datetime.now(tz=UTC)
        session = SessionData(
            user_id=uuid4(),
            created_at=now,
            expires_at=now + timedelta(hours=1),
        )

        assert session.is_expired() is False

    def test_session_data_is_expired_true(self) -> None:
        """Verify expired session check."""
        now = datetime.now(tz=UTC)
        session = SessionData(
            user_id=uuid4(),
            created_at=now - timedelta(hours=2),
            expires_at=now - timedelta(hours=1),
        )

        assert session.is_expired() is True


class TestGuards:
    """Test route guards."""

    def test_get_current_user_returns_none_when_missing(self) -> None:
        """Verify get_current_user returns None when no user in scope."""
        connection = SimpleNamespace(scope={})

        assert get_current_user(connection) is None

    def test_get_current_user_returns_user_when_present(self) -> None:
        """Verify get_current_user returns the user held in the scope."""
        user = User(username="u", email="u@example.com")
        connection = SimpleNamespace(scope={"user": user})

        assert get_current_user(connection) is user


class TestDeviceType:
    @pytest.mark.parametrize(
        ("user_agent", "expected"),
        [
            (
                (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36"
                ),
                "DESKTOP",
            ),
            (
                (
                    "Mozilla/5.0 (iPhone; CPU iPhone OS 14_6 like Mac OS X) "
                    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/14.1.1 "
                    "Mobile/15E148 Safari/604.1"
                ),
                "PHONE",
            ),
            ("Googlebot/2.1 (+http://www.google.com/bot.html)", "ROBOT"),
        ],
    )
    def test_device_type_detection(self, user_agent: str, expected: str) -> None:
        """Verify device type detection from user agent."""
        assert get_device_type(user_agents.parse(user_agent)) == expected


class TestDoNotTrack:
    """DNT and GPC both opt the visitor out of tracking."""

    @pytest.mark.parametrize(
        ("headers", "expected"),
        [
            ({"dnt": "1"}, True),
            ({"sec-gpc": "1"}, True),
            ({"dnt": " 1 "}, True),
            ({"dnt": "0", "sec-gpc": "0"}, False),
            ({}, False),
        ],
    )
    def test_is_dnt_enabled(self, headers: dict[str, str], expected: bool) -> None:
        assert is_dnt_enabled(headers) is expected


class TestApiAuth:
    """Test API authentication utilities."""

    def test_get_bearer_token_extracts_token(self) -> None:
        """Verify get_bearer_token extracts token from header."""

        class MockConnection:
            headers = {"authorization": "Bearer my_secret_token"}

        token = get_bearer_token(MockConnection())
        assert token == "my_secret_token"

    def test_get_bearer_token_returns_none_for_missing_header(self) -> None:
        """Verify get_bearer_token returns None for missing header."""

        class MockConnection:
            headers = {}

        token = get_bearer_token(MockConnection())
        assert token is None

    def test_get_bearer_token_returns_none_for_non_bearer(self) -> None:
        """Verify get_bearer_token returns None for non-Bearer auth."""

        class MockConnection:
            headers = {"authorization": "Basic dXNlcjpwYXNz"}

        token = get_bearer_token(MockConnection())
        assert token is None


class TestStatsUtilities:
    """Test stats service utilities."""

    @pytest.mark.parametrize(
        "value",
        ["2026-06-15 13:00:00", datetime(2026, 6, 15, 13)],  # noqa: DTZ001 - as PostgreSQL returns it
    )
    def test_as_utc(self, value: datetime | str) -> None:
        """SQLite returns truncated hours as strings, PostgreSQL as naive
        datetimes; both are UTC."""
        assert _as_utc(value) == datetime(2026, 6, 15, 13, tzinfo=UTC)

    def test_utcnow_returns_utc_time(self) -> None:
        """Verify utcnow helper returns UTC time."""
        now = utcnow()
        assert now.tzinfo == UTC


class TestIgnoredIPMatching:
    """IP filtering decides whether a hit is recorded, so it must be exact."""

    @pytest.mark.parametrize(
        ("ignored", "ip", "expected"),
        [
            ("10.0.0.0/8", "10.1.2.3", True),
            ("10.0.0.0/8", "11.1.2.3", False),
            ("10.0.0.0/8, 192.168.0.0/16", "192.168.5.5", True),
            ("", "10.1.2.3", False),
            # A v4 address must never match a v6 network, or vice versa.
            ("::1/128", "10.1.2.3", False),
            ("10.0.0.0/8", "::1", False),
            ("::1/128", "::1", True),
        ],
    )
    def test_in_networks(self, ignored: str, ip: str, expected: bool) -> None:
        project = Project(name="p", ignored_ips=ignored)
        assert _in_networks(ip_address(ip), project) is expected


def _request(headers: list[tuple[bytes, bytes]], client: tuple[str, int] | None):
    from litestar import Request

    return Request({"type": "http", "headers": headers, "client": client})


class TestGetClientIp:
    def test_forwarded_header_wins(self):
        request = _request([(b"x-forwarded-for", b"8.8.8.8")], ("127.0.0.1", 1))
        assert get_client_ip(request) == ip_address("8.8.8.8")

    def test_client_written_forwarded_entries_are_ignored(self):
        """Regression: the left-most entry is whatever the client sent."""
        request = _request(
            [(b"x-forwarded-for", b"1.2.3.4, 8.8.8.8")], ("127.0.0.1", 1)
        )
        assert get_client_ip(request) == ip_address("8.8.8.8")

    def test_headers_the_client_writes_are_ignored(self):
        """Regression: with no public forwarded address, ipware went on to
        X-Real-IP and the like, which anyone can send."""
        request = _request(
            [(b"x-forwarded-for", b"10.0.0.5"), (b"x-real-ip", b"8.8.8.8")],
            ("127.0.0.1", 1),
        )
        assert get_client_ip(request) != ip_address("8.8.8.8")

    def test_falls_back_to_peer_address(self):
        assert get_client_ip(_request([], ("1.1.1.1", 1))) == ip_address("1.1.1.1")

    def test_no_information(self):
        assert get_client_ip(_request([], None)) is None


def test_a_server_error_is_logged_with_its_traceback(caplog) -> None:
    """A 500 is a bug: its traceback goes to the log, the client gets none
    outside development."""
    from app.web.main import server_error_handler

    def fail() -> None:
        msg = "boom"
        raise ValueError(msg)

    try:
        fail()
    except ValueError as e:
        error = e
    request = SimpleNamespace(
        method="GET",
        url="http://testserver/projects/",
        headers={"accept": "application/json"},
        app=SimpleNamespace(
            state=SimpleNamespace(settings=SimpleNamespace(debug=False))
        ),
    )

    response = server_error_handler(cast("Request", request), error)

    [record] = caplog.records
    assert (
        record.getMessage() == "Unhandled exception on GET http://testserver/projects/"
    )
    assert record.exc_info is not None
    assert record.exc_info[1] is error
    assert response.status_code == 500
    assert "boom" not in str(response.content)


@pytest.mark.anyio
async def test_the_access_log_in_development(caplog) -> None:
    """A line per request, without address or query string; none for the
    static files."""
    import logging

    from app.web.main import access_log

    async def page(scope, receive, send) -> None:
        await send({"type": "http.response.start", "status": 404, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def sent(message) -> None:
        pass

    logged = access_log(page)
    caplog.set_level(logging.INFO, "app.web.main")
    for path in ("/nope/", "/static/theme.css"):
        scope = {
            "type": "http", "method": "GET", "path": path,
            "query_string": b"utm_source=x", "client": ("203.0.113.9", 1234),
        }  # fmt: skip
        await logged(scope, None, sent)

    [line] = [r.getMessage() for r in caplog.records]
    assert line.startswith("GET /nope/ 404 ")
    assert line.endswith(" ms")
    assert "203.0.113.9" not in line
