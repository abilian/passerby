"""Unit tests for encrypted session cookies."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from app.litestar_app.auth.session import SessionData, SessionManager
from app.litestar_app.config import Settings


def flip_char(value: str, index: int) -> str:
    """Change one character of a token, to simulate real tampering."""
    replacement = "A" if value[index] != "A" else "B"
    return value[:index] + replacement + value[index + 1 :]


class TestSessionManager:
    """Test session manager functionality with actual crypto operations."""

    def test_create_session(self, session_manager) -> None:
        """Verify a created session round-trips back to the same user."""
        user_id = uuid4()
        cookie = session_manager.create_session(user_id)

        assert session_manager.validate_session(cookie).user_id == user_id

    def test_validate_valid_session(self, session_manager) -> None:
        """Verify valid session validation."""
        user_id = uuid4()
        cookie = session_manager.create_session(user_id)
        session_data = session_manager.validate_session(cookie)

        assert session_data is not None
        assert session_data.user_id == user_id
        assert not session_data.is_expired()

    def test_session_expiration_check(self) -> None:
        """Verify session expiration logic."""
        now = datetime.now(tz=UTC)

        # Not expired session
        valid_session = SessionData(
            user_id=uuid4(),
            created_at=now,
            expires_at=now + timedelta(days=1),
        )
        assert valid_session.is_expired() is False

        # Expired session
        expired_session = SessionData(
            user_id=uuid4(),
            created_at=now - timedelta(days=2),
            expires_at=now - timedelta(days=1),
        )
        assert expired_session.is_expired() is True

    def test_tampered_session_rejected(self, session_manager) -> None:
        """Verify a cookie whose ciphertext was altered is rejected."""
        user_id = uuid4()
        cookie = session_manager.create_session(user_id)

        tampered_cookie = flip_char(cookie, 40)

        assert session_manager.validate_session(tampered_cookie) is None

    def test_session_from_another_secret_rejected(self, session_manager) -> None:
        """Verify a cookie minted with a different secret is rejected."""
        other = SessionManager(
            Settings(
                DATABASE_URL="sqlite+aiosqlite:///:memory:",
                DEBUG=True,
                SECRET_KEY="a-different-secret-key-entirely",
            )
        )
        foreign_cookie = other.create_session(uuid4())

        assert session_manager.validate_session(foreign_cookie) is None

    def test_truncated_session_rejected(self, session_manager) -> None:
        """Verify a truncated cookie is rejected."""
        cookie = session_manager.create_session(uuid4())

        assert session_manager.validate_session(cookie[:-10]) is None

    def test_malformed_cookie_rejected(self, session_manager) -> None:
        """Verify malformed cookies are rejected."""
        session_data = session_manager.validate_session("not_a_valid_cookie")
        assert session_data is None

    def test_session_data_serialization(self) -> None:
        """Verify session data can be serialized and deserialized."""
        user_id = uuid4()
        now = datetime.now(tz=UTC)

        session = SessionData(
            user_id=user_id,
            created_at=now,
            expires_at=now + timedelta(hours=1),
        )

        data_dict = session.to_dict()
        restored = SessionData.from_dict(data_dict)

        assert restored.user_id == user_id
        assert restored.created_at == now
        assert restored.expires_at == now + timedelta(hours=1)
