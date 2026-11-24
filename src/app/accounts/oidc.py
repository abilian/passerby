"""Signing in through the instance's identity provider (OpenID Connect).

NeoZen does the protocol: the state, the code's exchange, the ID token's
verification. The rules here are ours: which account an identity opens.

- An identity already linked to an account opens it, whatever its email has
  become: the provider's own identifier is what counts.
- Else its email does, if the provider verified it and its domain is one the
  settings allow: either alone would let in whoever can type an address. It
  opens the account with that email, or a new one, and is linked to it.
- Never an administrator's, nor staff's: whoever runs the provider would
  become one. They link their identity themselves, from their account page.

Nothing is written before the last check: a refused sign-in commits too (the
state it spent), with the redirect that says why.
"""

from __future__ import annotations

import hashlib
import logging
from enum import StrEnum
from typing import TYPE_CHECKING

from neozen.core.oauth_client import (
    OAuthClientError,
    OAuthClientService,
    OIDCProvider,
)
from neozen.core.utils import hex_id
from neozen.storage.sqlalchemy.repositories import (
    OAuthStateRepository,
    SocialAccountRepository,
)
from sqlalchemy import select

from app.accounts.models import User, normalize_email, user_with_email
from app.accounts.users import create_user

if TYPE_CHECKING:
    import httpx
    from neozen.core.oauth_client import (
        AuthorizationResult,
        CallbackResult,
        OAuthUserInfo,
    )
    from neozen.storage.sqlalchemy.models import SocialAccount
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.config import Settings

log = logging.getLogger(__name__)

CALLBACK_PATH = "/auth/oidc/callback"


class Refusal(StrEnum):
    """Why a sign-in through the provider, or a link to it, is refused."""

    FAILED = "failed"
    UNVERIFIED = "unverified"
    DOMAIN = "domain"
    STAFF = "staff"
    INACTIVE = "inactive"
    OTHER_IDENTITY = "other-identity"
    OTHER_ACCOUNT = "other-account"


# As the person reads them; {name} is the provider's (OIDC_NAME).
REASONS = {
    Refusal.FAILED: "Signing in with {name} didn't work: try again.",
    Refusal.UNVERIFIED: "Signing in with {name} gave no verified email address.",
    Refusal.DOMAIN: "Your email address is outside the domains that may sign in with {name}. An administrator can create an account for you.",
    Refusal.STAFF: "This account has administration rights: sign in with its password, then link {name} from its account page.",
    Refusal.INACTIVE: "This account is deactivated.",
    Refusal.OTHER_IDENTITY: "This account is linked to another identity of {name}: unlink that one first, from its account page.",
    Refusal.OTHER_ACCOUNT: "This identity of {name} opens another account.",
}


class SignInRefusedError(Exception):
    """The identity opens no account; the reason says why."""

    def __init__(self, reason: Refusal) -> None:
        super().__init__(reason)
        self.reason = reason


def provider_id(issuer: str) -> str:
    """What NeoZen stores identities under, 32 characters at most. It names
    the issuer: an identifier means nothing at another, where it may be
    someone else's."""
    return f"oidc-{hashlib.sha256(issuer.encode()).hexdigest()[:24]}"


class IdentityProvider:
    """The provider the settings name. Its discovery document is read once
    per process, at the first sign-in, and so are its keys, until a token is
    signed with a new one."""

    def __init__(self, settings: Settings, http: httpx.AsyncClient) -> None:
        self._settings = settings
        self._http = http
        self._discovered: OIDCProvider | None = None
        self.id = provider_id(settings.oidc_issuer)

    async def discovered(self) -> OIDCProvider:
        """OAuthClientError if it can't be reached, or isn't that issuer."""
        if self._discovered is None:
            self._discovered = await OIDCProvider.discover(
                self._settings.oidc_issuer,
                self._settings.oidc_client_id,
                self._settings.oidc_client_secret,
                http_client=self._http,
                provider_id=self.id,
                scopes=["openid", "email"],
                trust_email=self._settings.oidc_trust_email,
            )
        return self._discovered


class Identities:
    """The accounts' identities at the provider, in the caller's database
    session."""

    def __init__(
        self, db: AsyncSession, settings: Settings, provider: IdentityProvider
    ) -> None:
        self._db = db
        self._settings = settings
        self._provider = provider
        self._links = SocialAccountRepository(session=db)
        self._service = OAuthClientService(
            state_repository=OAuthStateRepository(session=db),
            social_account_repository=self._links,
        )

    async def begin(self, *, link_to: User | None = None) -> AuthorizationResult:
        """Where to send the browser, and the state it must bring back: to
        sign in, or to link the identity to an account."""
        try:
            await self._discover()
        except OAuthClientError as e:
            raise self._failed(e) from e
        return await self._service.begin_authorization(
            self._provider.id,
            self._settings.public_url.rstrip("/") + CALLBACK_PATH,
            existing_subject_id=link_to.subject_id if link_to else None,
        )

    async def receive(
        self, code: str, state: str, *, browser_state: str | None, error: str
    ) -> CallbackResult:
        """Who the provider says this is, once its answer is verified."""
        try:
            await self._discover()
            return await self._service.handle_callback(
                self._provider.id,
                code,
                state,
                browser_state=browser_state,
                error=error,
            )
        except OAuthClientError as e:
            raise self._failed(e) from e

    async def account_of(self, who: OAuthUserInfo) -> User:
        """The active account the identity opens; linked to it, from its
        first sign-in on."""
        user = await self._linked_user(who)
        if user is None:
            return await self._first_sign_in(who)
        if not user.is_active:
            raise SignInRefusedError(Refusal.INACTIVE)
        return user

    async def link(self, signed_in: User | None, result: CallbackResult) -> None:
        """Have the identity open the account that asked for it: the one
        still signed in, or the link would be another person's doing."""
        if signed_in is None or signed_in.subject_id != result.existing_subject_id:
            raise SignInRefusedError(Refusal.FAILED)
        linked = await self._linked_user(result.user_info)
        if linked is None:
            await self._add_link(signed_in, result.user_info)
        elif linked.id != signed_in.id:
            raise SignInRefusedError(Refusal.OTHER_ACCOUNT)

    async def linked(self, user: User) -> SocialAccount | None:
        """The account's identity at the provider, if it has one."""
        return await self._links.get_one_or_none(
            subject_id=user.subject_id, provider_id=self._provider.id
        )

    async def unlink(self, user: User) -> None:
        await self._service.unlink_account(user.subject_id, self._provider.id)

    async def _discover(self) -> None:
        self._service.register_provider_instance(await self._provider.discovered())

    async def _linked_user(self, who: OAuthUserInfo) -> User | None:
        link = await self._links.get_one_or_none(
            provider_id=self._provider.id, provider_user_id=who.provider_user_id
        )
        if link is None:
            return None
        return await self._db.scalar(
            select(User).where(User.subject_id == link.subject_id)
        )

    async def _first_sign_in(self, who: OAuthUserInfo) -> User:
        email = self._trusted_email(who)
        user = await self._db.scalar(user_with_email(email))
        if user is None:
            user = await self._new_account(email)
        elif not user.is_active:
            raise SignInRefusedError(Refusal.INACTIVE)
        elif user.is_staff:
            raise SignInRefusedError(Refusal.STAFF)
        await self._add_link(user, who)
        return user

    def _trusted_email(self, who: OAuthUserInfo) -> str:
        """The identity's email, as one that may open an account."""
        if not who.email or not who.email_verified:
            raise SignInRefusedError(Refusal.UNVERIFIED)
        email = normalize_email(who.email)
        if email.rpartition("@")[2] not in self._settings.oidc_domains:
            raise SignInRefusedError(Refusal.DOMAIN)
        return email

    async def _new_account(self, email: str) -> User:
        """An account without a password. Its username is the email's local
        part, or all of it if that is taken."""
        local_part = email.partition("@")[0]
        taken = await self._db.scalar(
            select(User.id).where(User.username == local_part)
        )
        user = await create_user(
            self._db, email, None, username=email if taken else local_part
        )
        await self._db.flush()  # the link refers to the account's subject
        return user

    async def _add_link(self, user: User, who: OAuthUserInfo) -> None:
        """Only which identity it is: NeoZen's `link_account` would keep the
        provider's tokens too, which the app has no use for."""
        if await self.linked(user):
            raise SignInRefusedError(Refusal.OTHER_IDENTITY)
        await self._links.create(
            id=hex_id(),
            subject_id=user.subject_id,
            provider_id=self._provider.id,
            provider_user_id=who.provider_user_id,
            email=who.email,
        )

    def _failed(self, error: OAuthClientError) -> SignInRefusedError:
        """For the operator, what failed; for the person, that it did. As a
        repr: some of it may come from the request."""
        log.warning("sign-in with %s failed: %r", self._settings.oidc_issuer, error)
        return SignInRefusedError(Refusal.FAILED)
