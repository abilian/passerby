from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from datetime import datetime, timedelta
from functools import cache

from advanced_alchemy.base import UUIDAuditBase
from argon2 import PasswordHasher
from argon2.exceptions import (
    InvalidHashError,
    VerificationError,
    VerifyMismatchError,
)
from sqlalchemy import CheckConstraint, String
from sqlalchemy.orm import Mapped, mapped_column, validates

from app.utils import utcnow

# Argon2id with the library's RFC 9106 defaults.
_hasher = PasswordHasher()

# Hashes written before the move to Argon2: "<salt hex>$<pbkdf2 key hex>".
_LEGACY_PBKDF2_ITERATIONS = 100000


def _hash_password(password: str) -> str:
    """Hash a password using Argon2id."""
    return _hasher.hash(password)


def _verify_legacy_password(password: str, password_hash: str) -> bool:
    """Verify a password against the superseded PBKDF2-SHA256 format."""
    try:
        salt_hex, key_hex = password_hash.split("$")
        salt = bytes.fromhex(salt_hex)
        expected_key = bytes.fromhex(key_hex)
    except ValueError:
        return False

    actual_key = hashlib.pbkdf2_hmac(
        "sha256", password.encode(), salt, _LEGACY_PBKDF2_ITERATIONS
    )
    return hmac.compare_digest(actual_key, expected_key)


def _is_argon2(password_hash: str) -> bool:
    """Check whether a stored hash is in Argon2 format."""
    return password_hash.startswith("$argon2")


def _verify_password(password: str, password_hash: str) -> bool:
    """Verify a password against a stored hash of either supported format."""
    if not _is_argon2(password_hash):
        return _verify_legacy_password(password, password_hash)
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def hash_api_token(token: str) -> str:
    """Hash an API token using SHA256."""
    return hashlib.sha256(token.encode()).hexdigest()


@cache
def _no_account_hash() -> str:
    return _hash_password(secrets.token_urlsafe(16))


def check_password_of_no_account(password: str) -> bool:
    """False, after as long as checking a real account's password takes:
    signing in with an unknown email mustn't answer faster, which would
    tell which emails have an account."""
    _verify_password(password, _no_account_hash())
    return False


def normalize_email(email: str) -> str:
    """An email as stored, and as looked up: trimmed, in lower case."""
    return email.strip().lower()


class User(UUIDAuditBase):
    __table_args__ = (
        CheckConstraint("is_staff OR NOT is_superuser", name="superusers_are_staff"),
    )

    username: Mapped[str] = mapped_column(String(150), unique=True)
    email: Mapped[str] = mapped_column(String(254), unique=True)

    # API token stored as SHA256 hash (plaintext never stored)
    api_token_hash: Mapped[str | None] = mapped_column(String(64), default=None)
    api_token_expires_at: Mapped[datetime | None] = mapped_column(default=None)

    password_hash: Mapped[str] = mapped_column(String(256))

    is_active: Mapped[bool] = mapped_column(default=True)
    # Sessions created before this are refused: set when the password
    # changes, or to sign out everywhere. Sessions live in cookies, so this
    # is how one is ended before it expires.
    sessions_valid_after: Mapped[datetime | None] = mapped_column(default=None)
    # Administrators (superusers) are staff too: the database sees to it,
    # so reading `is_staff` is enough to know who may see staff pages.
    is_staff: Mapped[bool] = mapped_column(default=False)
    is_superuser: Mapped[bool] = mapped_column(default=False)

    # IANA name of the timezone the user's browser reports. Calendar views
    # (days, "yesterday", "this month") are in this timezone.
    timezone: Mapped[str] = mapped_column(
        String(64), default="UTC", server_default="UTC"
    )

    @validates("email")
    def validate_email(self, key: str, value: str) -> str:
        value = normalize_email(value)
        if not re.match(r"[^@]+@[^@]+\.[^@]+", value):
            msg = "Invalid email address"
            raise ValueError(msg)
        return value

    def set_password(self, password: str) -> None:
        """Set the user's password (hashed)."""
        self.password_hash = _hash_password(password)

    def check_password(self, password: str) -> bool:
        """Check if the provided password matches the stored hash."""
        return _verify_password(password, self.password_hash)

    @property
    def needs_password_rehash(self) -> bool:
        """Whether the stored hash should be replaced after a successful login.

        True for hashes still in the superseded PBKDF2 format, and for
        Argon2 hashes made with weaker parameters than the current ones.
        Callers must re-hash from the plaintext they just verified.
        """
        if not _is_argon2(self.password_hash):
            return True
        return _hasher.check_needs_rehash(self.password_hash)

    def generate_api_token(self, expires_in_days: int = 365) -> str:
        """Generate a new API token.

        The plaintext token is returned once and should be shown to the user.
        Only the hash is stored in the database.

        Args:
            expires_in_days: Number of days until token expires (default 365)

        Returns:
            The plaintext token (only returned once, not stored)
        """
        token = secrets.token_urlsafe(32)
        self.api_token_hash = hash_api_token(token)
        self.api_token_expires_at = utcnow() + timedelta(days=expires_in_days)
        return token

    def end_sessions(self) -> None:
        """Sign out every session of this user, from now."""
        self.sessions_valid_after = utcnow()

    def accepts_session(self, created_at: datetime) -> bool:
        """Whether a session created then is still good for this user."""
        after = self.sessions_valid_after  # aware: a DateTimeUTC column
        return after is None or created_at >= after

    def revoke_api_token(self) -> None:
        """Revoke the current API token."""
        self.api_token_hash = None
        self.api_token_expires_at = None

    def __repr__(self) -> str:
        return f"<User {self.email}>"
