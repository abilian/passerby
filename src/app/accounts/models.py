"""Accounts: who signs in, as NeoZen keeps them (`Subject`: the email, the
password's hash, the active flag, and the sessions), and what analytics
knows of them (`User`: the username, the timezone, the roles until they
move to NeoZen too). This module is where the two meet: the rest of the
app reads a `User`, and imports nothing of NeoZen's."""

from __future__ import annotations

import hashlib
import re
import secrets
from datetime import datetime, timedelta
from uuid import uuid4

from advanced_alchemy.base import UUIDAuditBase
from neozen.storage.sqlalchemy.models import Subject
from pwdlib import PasswordHash
from pwdlib.exceptions import UnknownHashError
from sqlalchemy import CheckConstraint, ForeignKey, Select, String, select
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import utcnow

# Argon2id. Hashes from before 2026-09-14 (PBKDF2) that no sign-in upgraded
# since don't verify: an administrator resets those passwords.
PASSWORDS = PasswordHash.recommended()


def hash_api_token(token: str) -> str:
    """Hash an API token using SHA256."""
    return hashlib.sha256(token.encode()).hexdigest()


def normalize_email(email: str) -> str:
    """An email as stored, and as looked up: trimmed, in lower case."""
    return email.strip().lower()


class User(UUIDAuditBase):
    __table_args__ = (
        CheckConstraint("is_staff OR NOT is_superuser", name="superusers_are_staff"),
    )

    # Who signs in: the email, the password and the active flag are the
    # subject's, and nowhere else. Loaded with the user, always.
    subject_id: Mapped[str] = mapped_column(
        ForeignKey(Subject.id, ondelete="CASCADE"), unique=True
    )
    subject: Mapped[Subject] = relationship(Subject, lazy="joined", innerjoin=True)

    username: Mapped[str] = mapped_column(String(150), unique=True)

    # API token stored as SHA256 hash (plaintext never stored)
    api_token_hash: Mapped[str | None] = mapped_column(String(64), default=None)
    api_token_expires_at: Mapped[datetime | None] = mapped_column(default=None)

    # Administrators (superusers) are staff too: the database sees to it,
    # so reading `is_staff` is enough to know who may see staff pages.
    is_staff: Mapped[bool] = mapped_column(default=False)
    is_superuser: Mapped[bool] = mapped_column(default=False)

    # IANA name of the timezone the user's browser reports. Calendar views
    # (days, "yesterday", "this month") are in this timezone.
    timezone: Mapped[str] = mapped_column(
        String(64), default="UTC", server_default="UTC"
    )

    @classmethod
    def new(
        cls,
        email: str,
        username: str,
        password: str | None = None,
        **fields: object,
    ) -> User:
        """A new account, with its subject: not added to any session. Without
        a password, no password signs it in. Raises ValueError for an email
        that isn't one."""
        email = normalize_email(email)
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            msg = "Invalid email address"
            raise ValueError(msg)
        user_id = uuid4()
        # The same id on both sides: one less thing to tell apart in the
        # database. Nothing relies on it: the link is `subject_id`.
        user = cls(
            id=user_id,
            username=username,
            subject=Subject(id=str(user_id), email=email, is_active=True),
            **fields,
        )
        if password is not None:
            user.set_password(password)
        return user

    @property
    def email(self) -> str:
        return self.subject.email

    @property
    def is_active(self) -> bool:
        """Whether the account may sign in, and its sessions count."""
        return self.subject.is_active

    @is_active.setter
    def is_active(self, active: bool) -> None:
        self.subject.is_active = active

    def set_password(self, password: str) -> None:
        """Set the user's password (hashed). Ending the account's other
        sessions is the caller's: see `app.accounts.sessions`."""
        self.subject.hashed_password = PASSWORDS.hash(password)
        self.subject.password_changed_at = utcnow()

    def check_password(self, password: str) -> bool:
        """Whether this is the user's password. A hash in a format no
        longer read (PBKDF2) matches nothing."""
        hashed = self.subject.hashed_password
        if hashed is None:
            return False
        try:
            return PASSWORDS.verify(password, hashed)
        except UnknownHashError:
            return False

    def generate_api_token(self, expires_in_days: int = 365) -> str:
        """Generate a new API token.

        The plaintext token is returned once and should be shown to the user.
        Only the hash is stored in the database.
        """
        token = secrets.token_urlsafe(32)
        self.api_token_hash = hash_api_token(token)
        self.api_token_expires_at = utcnow() + timedelta(days=expires_in_days)
        return token

    def revoke_api_token(self) -> None:
        """Revoke the current API token."""
        self.api_token_hash = None
        self.api_token_expires_at = None

    def __repr__(self) -> str:
        return f"<User {self.username}>"


def user_with_email(email: str) -> Select[tuple[User]]:
    """The account with this email, to look up (emails are unique)."""
    return (
        select(User).join(User.subject).where(Subject.email == normalize_email(email))
    )


def users_by_email() -> Select[tuple[User]]:
    """Every account, in the order of their emails."""
    return select(User).join(User.subject).order_by(Subject.email)
