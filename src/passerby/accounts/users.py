"""Creating users, for the command line and the administration screen."""

from __future__ import annotations

import secrets
from typing import TYPE_CHECKING

from neozen.core.exceptions import InvalidRequestError
from neozen.core.factors.password import (
    InvalidCredentialsError,
    create_password_factor,
)
from neozen.core.identifiers.email import create_email_identifier
from neozen.core.organizations import no_resources
from neozen.storage.sqlalchemy.factories import organization_service
from neozen.storage.sqlalchemy.repositories import SubjectRepository
from sqlalchemy import select

from passerby.accounts.models import PASSWORDS, Subject, User, normalize_email
from passerby.accounts.roles import Role

if TYPE_CHECKING:
    from neozen.storage.sqlalchemy.models import Organization
    from sqlalchemy.ext.asyncio import AsyncSession


MAX_ORGANIZATION_NAME = 128


class UserError(ValueError):
    """A user can't be created as asked; the message says why."""


def generated_password() -> str:
    """A password for someone to change on first sign-in: 16 characters."""
    return secrets.token_urlsafe(12)


async def create_user(
    db: AsyncSession,
    email: str,
    password: str | None,
    *,
    username: str = "",
    superuser: bool = False,
) -> User:
    """A new user, added to the session. The username defaults to the
    email's local part; an administrator is staff too. Without a password,
    only the identity provider signs the account in."""
    email = normalize_email(email)
    if await db.scalar(select(Subject.id).where(Subject.email == email)):
        msg = f"A user with email {email} already exists"
        raise UserError(msg)
    username = username.strip() or email.split("@", maxsplit=1)[0]
    if await db.scalar(select(User).where(User.username == username)):
        msg = f"The username {username} is taken"
        raise UserError(msg)
    try:
        user = User.new(
            email,
            username,
            password,
            roles=(Role.ADMINISTRATOR,) if superuser else (),
        )
    except ValueError as e:  # the model's own checks (the email's form)
        raise UserError(str(e)) from e
    db.add(user)
    await db.flush()  # the organization refers to the account's subject
    await personal_organization(db, user)
    return user


async def personal_organization(db: AsyncSession, user: User) -> Organization:
    """The organization an account starts with: named after it, owned by it.
    Nothing reads its slug, which NeoZen wants unique."""
    return await organization_service(db, resources_in=no_resources).create(
        user.username[:MAX_ORGANIZATION_NAME], user.id.hex, owner_id=user.subject_id
    )


async def authenticate(db: AsyncSession, email: str, password: str) -> User | None:
    """The active account this email and password sign in, or None. NeoZen's
    password factor checks them: an unknown email takes as long as a wrong
    password, and a hash made with weaker parameters is rewritten."""
    subjects = SubjectRepository(session=db)
    factor = create_password_factor(
        create_email_identifier(subjects), subjects, PASSWORDS
    )
    try:
        subject = await factor.authenticate(
            {"identifier": normalize_email(email), "password": password}
        )
    except (InvalidCredentialsError, InvalidRequestError):
        return None
    return await db.scalar(select(User).where(User.subject_id == subject.id))
