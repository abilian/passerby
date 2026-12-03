"""Accounts: who signs in, as NeoZen keeps them (`Subject`: the email, the
password's hash, the active flag, and the sessions), and what analytics
knows of them (`User`: the username, the timezone). This module is where the
two meet: the rest of the app reads a `User`, and of NeoZen's, what
`passerby.organizations` makes of it."""

from __future__ import annotations

import hashlib
import re
import secrets
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from advanced_alchemy.base import UUIDAuditBase
from neozen.core.authz.models import ScopeType
from neozen.core.crypto import generate_token
from neozen.storage.sqlalchemy.models import RoleAssignment, Subject
from pwdlib import PasswordHash
from pwdlib.exceptions import UnknownHashError
from sqlalchemy import ForeignKey, Select, String, and_, false, select
from sqlalchemy.orm import Mapped, foreign, mapped_column, relationship

from passerby.accounts.roles import ROLE_IDS, Role
from passerby.db import utcnow

# Argon2id. Hashes from before 2026-09-14 (PBKDF2) that no sign-in upgraded
# since don't verify: an administrator resets those passwords.
PASSWORDS = PasswordHash.recommended()


def hash_api_token(token: str) -> str:
    """Hash an API token using SHA256."""
    return hashlib.sha256(token.encode()).hexdigest()


def as_utc(moment: datetime) -> datetime:
    """A time from NeoZen's tables: SQLite gives it back without its UTC."""
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def normalize_email(email: str) -> str:
    """An email as stored, and as looked up: trimmed, in lower case."""
    return email.strip().lower()


MAX_EMAIL = 254


def parse_email(text: str) -> str:
    """An email as stored; ValueError for one that isn't."""
    email = normalize_email(text)
    if len(email) > MAX_EMAIL or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        msg = "Invalid email address"
        raise ValueError(msg)
    return email


class User(UUIDAuditBase):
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
    # Whether the token may write (import history, add notes), or only read.
    api_token_writes: Mapped[bool] = mapped_column(
        default=False, server_default=false()
    )

    # The subject's roles on the instance, NeoZen's assignments: loaded with
    # the user, as every page's menu asks. Those in organizations and on
    # projects are passerby.organizations'.
    role_assignments: Mapped[list[RoleAssignment]] = relationship(
        RoleAssignment,
        primaryjoin=lambda: and_(
            User.subject_id == foreign(RoleAssignment.subject_id),
            RoleAssignment.scope_type == ScopeType.GLOBAL,
        ),
        lazy="selectin",
        cascade="all, delete-orphan",
    )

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
        *,
        roles: tuple[Role, ...] = (),
        **fields: object,
    ) -> User:
        """A new account, with its subject and roles: not added to any
        session. Without a password, no password signs it in. Raises
        ValueError for an email that isn't one."""
        email = parse_email(email)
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
        for role in roles:
            user.grant(role)
        return user

    def _assignment(self, role: Role) -> RoleAssignment | None:
        """NeoZen keeps one per role, expired or not."""
        return next(
            (
                a
                for a in self.role_assignments
                if a.role_id == ROLE_IDS[role] and a.scope_type == ScopeType.GLOBAL
            ),
            None,
        )

    def has_role(self, role: Role) -> bool:
        """Whether the account holds the role on the instance, unexpired."""
        held = self._assignment(role)
        return held is not None and (
            held.expires_at is None or as_utc(held.expires_at) > utcnow()
        )

    @property
    def is_superuser(self) -> bool:
        """An administrator: manages accounts and the instance's rules."""
        return self.has_role(Role.ADMINISTRATOR)

    @property
    def is_staff(self) -> bool:
        """Sees the staff pages; administrators do too."""
        return self.is_superuser or self.has_role(Role.STAFF)

    def grant(self, role: Role) -> None:
        """Give the account a role on the instance; an expired one again."""
        if self.has_role(role):
            return
        held = self._assignment(role)
        if held is not None:
            held.granted_at, held.expires_at = utcnow(), None
            return
        # As NeoZen's RoleService.assign_role makes them.
        self.role_assignments.append(
            RoleAssignment(
                id=generate_token(prefix="role_"),
                role_id=ROLE_IDS[role],
                scope_type=ScopeType.GLOBAL,
                granted_at=utcnow(),
            )
        )

    def revoke(self, role: Role) -> None:
        """Take a role on the instance back from the account."""
        held = self._assignment(role)
        if held is not None:
            self.role_assignments.remove(held)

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

    @property
    def has_password(self) -> bool:
        """Whether a password can sign the account in: one made through the
        identity provider has none until it is given one."""
        return self.subject.hashed_password is not None

    def set_password(self, password: str) -> None:
        """Set the user's password (hashed). Ending the account's other
        sessions is the caller's: see `passerby.accounts.sessions`."""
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

    def generate_api_token(
        self, expires_in_days: int = 365, *, writes: bool = False
    ) -> str:
        """Generate a new API token, that only reads unless it `writes`.

        The plaintext token is returned once and should be shown to the user.
        Only the hash is stored in the database.
        """
        token = secrets.token_urlsafe(32)
        self.api_token_hash = hash_api_token(token)
        self.api_token_expires_at = utcnow() + timedelta(days=expires_in_days)
        self.api_token_writes = writes
        return token

    def revoke_api_token(self) -> None:
        """Revoke the current API token."""
        self.api_token_hash = None
        self.api_token_expires_at = None
        self.api_token_writes = False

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
