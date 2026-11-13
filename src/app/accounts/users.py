"""Creating users, for the command line and the administration screen."""

from __future__ import annotations

import secrets
from typing import TYPE_CHECKING

from sqlalchemy import select

from app.accounts.models import User, normalize_email

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


class UserError(ValueError):
    """A user can't be created as asked; the message says why."""


def generated_password() -> str:
    """A password for someone to change on first sign-in: 16 characters."""
    return secrets.token_urlsafe(12)


async def create_user(
    db: AsyncSession,
    email: str,
    password: str,
    *,
    username: str = "",
    superuser: bool = False,
) -> User:
    """A new user, added to the session. The username defaults to the
    email's local part; an administrator is staff too."""
    email = normalize_email(email)
    if await db.scalar(select(User).where(User.email == email)):
        msg = f"A user with email {email} already exists"
        raise UserError(msg)
    username = username.strip() or email.split("@", maxsplit=1)[0]
    if await db.scalar(select(User).where(User.username == username)):
        msg = f"The username {username} is taken"
        raise UserError(msg)
    try:
        user = User(
            email=email,
            username=username,
            is_staff=superuser,
            is_superuser=superuser,
        )
    except ValueError as e:  # the model's own checks (the email's form)
        raise UserError(str(e)) from e
    user.set_password(password)
    db.add(user)
    return user
