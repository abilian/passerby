"""Session management for authentication."""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID

from cryptography.fernet import Fernet, InvalidToken

from app.utils import utcnow

if TYPE_CHECKING:
    from litestar import Response

    from app.litestar_app.config import Settings


@dataclass
class SessionData:
    """Data stored in an auth session."""

    user_id: UUID
    created_at: datetime
    expires_at: datetime

    def is_expired(self) -> bool:
        """Check if session has expired."""
        return utcnow() > self.expires_at

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for serialization."""
        return {
            "user_id": str(self.user_id),
            "created_at": self.created_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SessionData:
        """Create from dictionary."""
        return cls(
            user_id=UUID(data["user_id"]),
            created_at=datetime.fromisoformat(data["created_at"]),
            expires_at=datetime.fromisoformat(data["expires_at"]),
        )


class SessionManager:
    """Manages authentication sessions using encrypted cookies.

    Cookies are encrypted with Fernet, which is AES-128-CBC with an
    HMAC-SHA256 authentication tag: tampering is rejected on decrypt, and
    the payload (user_id, timestamps) is never visible to the client.
    """

    def __init__(self, settings: Settings) -> None:
        self._secret_key = settings.secret_key.encode()
        self._session_timeout = settings.auth_session_timeout
        self._cookie_name = settings.auth_cookie_name
        self._secure_cookie = not settings.debug

        # Derive Fernet key from secret (must be 32 bytes, base64-urlsafe encoded)
        # We use SHA256 to derive a consistent 32-byte key from any secret
        derived_key = hashlib.sha256(self._secret_key).digest()
        fernet_key = base64.urlsafe_b64encode(derived_key)
        self._cipher = Fernet(fernet_key)

    @property
    def cookie_name(self) -> str:
        """Get the cookie name for sessions."""
        return self._cookie_name

    def create_session(self, user_id: UUID) -> str:
        """Create a new session and return the encrypted+signed cookie value."""
        now = utcnow()
        session_data = SessionData(
            user_id=user_id,
            created_at=now,
            expires_at=now + timedelta(seconds=self._session_timeout),
        )
        return self._encode_session(session_data)

    def sign_in(self, response: Response, user_id: UUID) -> None:
        """Put a new session for the user on a response, as a cookie."""
        response.set_cookie(
            key=self._cookie_name,
            value=self.create_session(user_id),
            max_age=self._session_timeout,
            path="/",
            httponly=True,
            samesite="lax",
            secure=self._secure_cookie,  # plain HTTP in development
        )

    def validate_session(self, cookie_value: str) -> SessionData | None:
        """Validate a session cookie and return session data if valid."""
        session_data = self._decode_session(cookie_value)
        if session_data is None:
            return None
        if session_data.is_expired():
            return None
        return session_data

    def _encode_session(self, session_data: SessionData) -> str:
        """Encode session data into an encrypted cookie value."""
        payload = json.dumps(session_data.to_dict()).encode()
        return self._cipher.encrypt(payload).decode()

    def _decode_session(self, cookie_value: str) -> SessionData | None:
        """Decode and verify a session cookie value.

        Returns None for anything that is not a cookie this server issued;
        a malformed or tampered cookie is an unauthenticated request, not an
        error worth propagating.
        """
        try:
            payload = self._cipher.decrypt(cookie_value.encode())
            return SessionData.from_dict(json.loads(payload))
        except (ValueError, KeyError, json.JSONDecodeError, InvalidToken):
            return None
