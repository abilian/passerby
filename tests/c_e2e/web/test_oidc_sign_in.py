"""Signing in through the identity provider, over HTTP, against a fake one:
whose account an identity opens, and who is refused."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from abilian_ds.lint import check_document
from litestar.testing import AsyncTestClient
from neozen.storage.sqlalchemy.models import OAuthState, SocialAccount

from passerby.accounts.models import Role, User, user_with_email
from passerby.accounts.oidc import provider_id
from passerby.web.auth.identity import STATE_COOKIE
from tests.c_e2e.conftest import E2ETestSettings, add_user, as_device, create_test_app
from tests.identity_provider import FakeProvider, Person

if TYPE_CHECKING:
    from httpx import Response

pytestmark = pytest.mark.anyio

APP = "http://testserver.local"
ADA = Person("ada-1", "Ada@Example.com")


def settings_for(provider: FakeProvider, **kwargs: Any) -> E2ETestSettings:
    values: dict[str, Any] = {
        "OIDC_ISSUER": provider.issuer,
        "OIDC_CLIENT_ID": provider.client_id,
        "OIDC_CLIENT_SECRET": provider.client_secret,
        "OIDC_NAME": "Example login",
        "OIDC_ALLOWED_DOMAINS": "example.com, example.net",
        "PUBLIC_URL": f"{APP}/",
        **kwargs,
    }
    return E2ETestSettings(**values)


@pytest.fixture
def provider() -> FakeProvider:
    return FakeProvider()


@pytest.fixture
def app(db_session, provider):
    return create_test_app(settings_for(provider), provider)


async def sign_in(
    client: AsyncTestClient, provider: FakeProvider, person: Person
) -> Response:
    """Through the provider, from the sign-in page's button on."""
    away = await client.post("/auth/oidc", follow_redirects=False)
    back = provider.approve(away.headers["location"], person)
    return await client.get(back, follow_redirects=False)


async def link(
    client: AsyncTestClient, provider: FakeProvider, person: Person, password: str
) -> Response:
    """From the account page."""
    away = await client.post(
        "/account/identity", data={"current": password}, follow_redirects=False
    )
    back = provider.approve(away.headers["location"], person)
    return await client.get(back, follow_redirects=False)


async def who(client: AsyncTestClient) -> str | None:
    """Whose session the browser holds."""
    me = await client.get("/api/v1/me")
    return me.json()["email"] if me.status_code == 200 else None


def emails(db_session) -> list[str]:
    db_session.expire_all()
    return sorted(user.email for user in db_session.query(User))


def links(db_session) -> list[str]:
    db_session.expire_all()
    return [link.provider_user_id for link in db_session.query(SocialAccount)]


def stored(db_session, email: str) -> User:
    db_session.expire_all()
    return db_session.scalars(user_with_email(email)).one()


# ---------------------------------------------------------------- the way in


async def test_without_a_provider_there_is_nothing(litestar_app) -> None:
    async with AsyncTestClient(app=litestar_app) as client:
        page = await client.get("/auth/login")
        begin = await client.post("/auth/oidc")
        callback = await client.get("/auth/oidc/callback?code=a&state=b")

    assert "/auth/oidc" not in page.text
    assert (begin.status_code, callback.status_code) == (404, 404)


async def test_the_sign_in_page_offers_it_beside_the_password(app) -> None:
    async with AsyncTestClient(app=app) as client:
        page = await client.get("/auth/login")

    assert "Sign in with Example login" in page.text
    assert 'action="/auth/login"' in page.text


async def test_the_pages_pass_the_document_checks(
    app, provider, owner, owner_cookies
) -> None:
    """With a provider: signing in, and the account page before the link,
    after it, and without a password."""
    async with AsyncTestClient(app=app) as client:
        pages = [await client.get("/auth/login?refused=domain")]
        as_device(client, owner_cookies)
        pages += [await client.get("/account/")]
        await link(client, provider, Person("o-1", None), "owner-password")
        pages += [await client.get("/account/")]
        as_device(client, {})
        await sign_in(client, provider, ADA)
        pages += [await client.get("/account/")]

    for page in pages:
        assert check_document(Path(page.url.path), page.text) == []


async def test_the_browser_keeps_the_state(app, provider) -> None:
    async with AsyncTestClient(app=app) as client:
        away = await client.post("/auth/oidc", follow_redirects=False)

    cookie = away.headers["set-cookie"].lower()
    assert cookie.startswith(f"{STATE_COOKIE}=")
    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    assert "path=/auth/oidc" in cookie
    assert f"redirect_uri={APP}/auth/oidc/callback" in away.headers["location"].replace(
        "%3A", ":"
    ).replace("%2F", "/")


async def test_another_site_cant_begin_it(app, db_session) -> None:
    async with AsyncTestClient(app=app) as client:
        refused = await client.post(
            "/auth/oidc", headers={"sec-fetch-site": "cross-site"}
        )

    assert refused.status_code == 403
    assert db_session.query(OAuthState).count() == 0


# ------------------------------------------------------- whose account it opens


async def test_a_first_sign_in_creates_an_account(app, db_session, provider) -> None:
    async with AsyncTestClient(app=app) as client:
        response = await sign_in(client, provider, ADA)
        signed_in = await who(client)
        page = await client.get("/account/")

    assert response.headers["location"] == "/dashboard/"
    assert signed_in == "ada@example.com"
    ada = stored(db_session, "ada@example.com")
    assert (ada.username, ada.has_password, ada.is_staff) == ("ada", False, False)
    assert "This account has no password" in page.text
    assert "Unlink it" not in page.text  # it would lock the account out


async def test_a_taken_username(app, db_session, provider) -> None:
    add_user(db_session, User.new("ada@example.org", "ada"))
    async with AsyncTestClient(app=app) as client:
        await sign_in(client, provider, ADA)

    assert stored(db_session, "ada@example.com").username == "ada@example.com"


async def test_a_first_sign_in_opens_the_account_with_that_email(
    app, db_session, provider, owner
) -> None:
    async with AsyncTestClient(app=app) as client:
        await sign_in(client, provider, Person("o-1", "Owner@example.com"))
        signed_in = await who(client)

    assert signed_in == "owner@example.com"
    assert emails(db_session) == ["owner@example.com"]
    assert stored(db_session, "owner@example.com").check_password("owner-password")


async def test_later_sign_ins_go_by_the_providers_identifier(
    app, db_session, provider
) -> None:
    """Not by the email, which has changed, and left the allowed domains."""
    async with AsyncTestClient(app=app) as client:
        await sign_in(client, provider, ADA)
        as_device(client, {})
        await sign_in(client, provider, Person(ADA.sub, "ada@elsewhere.org", False))
        signed_in = await who(client)

    assert signed_in == "ada@example.com"
    assert emails(db_session) == ["ada@example.com"]


async def test_the_providers_tokens_arent_kept(app, db_session, provider) -> None:
    async with AsyncTestClient(app=app) as client:
        await sign_in(client, provider, ADA)

    row = db_session.query(SocialAccount).one()
    assert (row.access_token, row.refresh_token) == (None, None)
    assert db_session.query(OAuthState).count() == 0


@pytest.mark.parametrize(
    ("person", "why"),
    [
        (Person("x", "x@elsewhere.org"), "outside the domains"),
        (Person("x", "x@sub.example.com"), "outside the domains"),
        (Person("x", "x@example.com@elsewhere.org"), "outside the domains"),
        (Person("x", "owner@example.com", verified=False), "no verified email"),
        (Person("x", "owner@example.com", verified=None), "no verified email"),
        (Person("x", None), "no verified email"),
    ],
)
async def test_other_addresses_are_refused(
    app, db_session, provider, owner, person, why
) -> None:
    async with AsyncTestClient(app=app) as client:
        response = await sign_in(client, provider, person)
        page = await client.get(response.headers["location"])
        signed_in = await who(client)

    assert why in page.text
    assert signed_in is None
    assert emails(db_session) == ["owner@example.com"]
    assert links(db_session) == []


async def test_a_provider_trusted_to_verify_every_address(db_session, provider) -> None:
    """It says nothing: trusted. It says unverified: believed."""
    app = create_test_app(settings_for(provider, OIDC_TRUST_EMAIL=True), provider)
    async with AsyncTestClient(app=app) as client:
        await sign_in(client, provider, Person("b", "bob@example.com", False))
        unverified = await who(client)
        await sign_in(client, provider, Person("a", "ada@example.com", None))
        silent = await who(client)

    assert (unverified, silent) == (None, "ada@example.com")


async def test_without_allowed_domains_no_email_opens_an_account(
    db_session, provider, owner
) -> None:
    app = create_test_app(settings_for(provider, OIDC_ALLOWED_DOMAINS=""), provider)
    async with AsyncTestClient(app=app) as client:
        await sign_in(client, provider, Person("o", "owner@example.com"))

        assert await who(client) is None


async def test_a_reassigned_address_doesnt_open_the_former_holders_account(
    app, db_session, provider
) -> None:
    async with AsyncTestClient(app=app) as client:
        await sign_in(client, provider, ADA)
        as_device(client, {})
        response = await sign_in(client, provider, Person("ada-2", ADA.email))
        page = await client.get(response.headers["location"])
        signed_in = await who(client)

    assert "linked to another identity" in page.text
    assert signed_in is None
    assert links(db_session) == ["ada-1"]


@pytest.mark.parametrize("linked", [True, False])
async def test_a_deactivated_account_stays_closed(
    app, db_session, provider, linked
) -> None:
    if not linked:
        add_user(db_session, User.new("ada@example.com", "ada"))
    async with AsyncTestClient(app=app) as client:
        if linked:
            await sign_in(client, provider, ADA)
            as_device(client, {})
        stored(db_session, "ada@example.com").is_active = False
        db_session.commit()
        response = await sign_in(client, provider, ADA)
        page = await client.get(response.headers["location"])
        signed_in = await who(client)

    assert "This account is deactivated." in page.text
    assert signed_in is None
    assert links(db_session) == (["ada-1"] if linked else [])


# --------------------------------------------------- administrators, and links


@pytest.mark.parametrize("role", Role)
async def test_an_email_never_opens_an_administrators_account(
    app, db_session, provider, role
) -> None:
    add_user(db_session, User.new("ada@example.com", "ada", roles=(role,)))
    async with AsyncTestClient(app=app) as client:
        response = await sign_in(client, provider, ADA)
        page = await client.get(response.headers["location"])
        signed_in = await who(client)

    assert "administration rights" in page.text
    assert signed_in is None
    assert links(db_session) == []


async def test_an_administrator_links_their_identity(
    app, db_session, provider, admin, admin_cookies
) -> None:
    person = Person("a-1", "someone@elsewhere.org", verified=False)
    async with AsyncTestClient(app=app) as client:
        as_device(client, admin_cookies)
        response = await link(client, provider, person, "admin-password")
        page = await client.get(response.headers["location"])
        as_device(client, {})
        await sign_in(client, provider, person)
        signed_in = await who(client)

    assert "Your identity is linked" in page.text
    assert "someone@elsewhere.org" in page.text
    assert signed_in == "admin@example.com"
    assert emails(db_session) == ["admin@example.com"]


async def test_linking_takes_the_password(
    app, db_session, owner, owner_cookies
) -> None:
    async with AsyncTestClient(app=app, cookies=owner_cookies) as client:
        response = await client.post("/account/identity", data={"current": "wrong"})

    assert response.status_code == 400
    assert "The current password is wrong." in response.text
    assert db_session.query(OAuthState).count() == 0


async def test_a_link_begun_by_another_account_is_refused(
    app, db_session, provider, owner, owner_cookies, client_user, client_cookies
) -> None:
    """The browser signed in as someone else meanwhile: that account's
    identity mustn't become the one that opens this account."""
    async with AsyncTestClient(app=app) as client:
        as_device(client, owner_cookies)
        away = await client.post(
            "/account/identity",
            data={"current": "owner-password"},
            follow_redirects=False,
        )
        back = provider.approve(away.headers["location"], ADA)
        as_device(client, client_cookies)
        client.cookies.set(STATE_COOKIE, away.cookies[STATE_COOKIE])
        response = await client.get(back, follow_redirects=False)

    assert response.headers["location"] == "/account/?refused=failed"
    assert links(db_session) == []


async def test_an_identity_opens_one_account(
    app, db_session, provider, owner, owner_cookies
) -> None:
    async with AsyncTestClient(app=app) as client:
        await sign_in(client, provider, ADA)
        as_device(client, owner_cookies)
        response = await link(client, provider, ADA, "owner-password")
        page = await client.get(response.headers["location"])

    assert "opens another account" in page.text
    assert links(db_session) == ["ada-1"]


async def test_an_account_has_one_identity(
    app, db_session, provider, owner, owner_cookies
) -> None:
    async with AsyncTestClient(app=app) as client:
        as_device(client, owner_cookies)
        await link(client, provider, ADA, "owner-password")
        response = await link(client, provider, Person("ada-2", None), "owner-password")

    assert response.headers["location"] == "/account/?refused=other-identity"
    assert links(db_session) == ["ada-1"]


async def test_unlinking(app, db_session, provider, owner, owner_cookies) -> None:
    async with AsyncTestClient(app=app) as client:
        as_device(client, owner_cookies)
        await link(client, provider, ADA, "owner-password")
        page = await client.post("/account/identity/unlink")

    assert "Your identity is unlinked." in page.text
    assert links(db_session) == []


async def test_an_account_without_a_password_keeps_its_identity(
    app, db_session, provider
) -> None:
    async with AsyncTestClient(app=app) as client:
        await sign_in(client, provider, ADA)
        refused = await client.post("/account/identity/unlink")

    assert refused.status_code == 400
    assert links(db_session) == ["ada-1"]


# ------------------------------------------------------------- what can go wrong


async def test_a_callback_from_another_browser_is_refused(
    app, db_session, provider
) -> None:
    """Someone else's sign-in, sent as a link: the browser kept no state."""
    async with AsyncTestClient(app=app) as client:
        away = await client.post("/auth/oidc", follow_redirects=False)
        back = provider.approve(away.headers["location"], ADA)
        as_device(client, {})
        response = await client.get(back, follow_redirects=False)
        signed_in = await who(client)

    assert response.headers["location"] == "/auth/login?refused=failed"
    assert signed_in is None
    assert emails(db_session) == []


async def test_a_callback_works_once(app, provider) -> None:
    async with AsyncTestClient(app=app) as client:
        away = await client.post("/auth/oidc", follow_redirects=False)
        state = away.cookies[STATE_COOKIE]
        back = provider.approve(away.headers["location"], ADA)
        await client.get(back, follow_redirects=False)
        as_device(client, {STATE_COOKIE: state})
        response = await client.get(back, follow_redirects=False)

    assert response.headers["location"] == "/auth/login?refused=failed"


async def test_a_refused_sign_in_spends_its_state(app, db_session, provider) -> None:
    async with AsyncTestClient(app=app) as client:
        await sign_in(client, provider, Person("x", "x@elsewhere.org"))

    assert db_session.query(OAuthState).count() == 0


async def test_declined_at_the_provider(app, provider) -> None:
    async with AsyncTestClient(app=app) as client:
        await client.post("/auth/oidc", follow_redirects=False)
        page = await client.get("/auth/oidc/callback?error=access_denied&state=x")

    assert "Signing in with Example login didn&#39;t work" in page.text


async def test_the_provider_is_down(app, provider) -> None:
    provider.down = True
    async with AsyncTestClient(app=app) as client:
        page = await client.post("/auth/oidc")
        provider.down = False
        away = await client.post("/auth/oidc", follow_redirects=False)

    assert "Signing in with Example login didn&#39;t work" in page.text
    assert away.headers["location"].startswith(provider.issuer)


async def test_another_issuers_discovery_document_is_refused(
    db_session, provider
) -> None:
    app = create_test_app(
        settings_for(provider, OIDC_ISSUER=f"{provider.issuer}/other"), provider
    )
    async with AsyncTestClient(app=app) as client:
        response = await client.post("/auth/oidc", follow_redirects=False)

    assert response.headers["location"] == "/auth/login?refused=failed"


async def test_a_new_issuer_doesnt_inherit_the_formers_identities(
    app, db_session, provider, admin, admin_cookies
) -> None:
    """The same identifier there is someone else's."""
    other = FakeProvider(issuer="https://other.example.org")
    async with AsyncTestClient(app=app) as client:
        as_device(client, admin_cookies)
        await link(client, provider, Person("1", "admin@example.com"), "admin-password")
    moved = create_test_app(settings_for(other), other)
    async with AsyncTestClient(app=moved) as client:
        await sign_in(client, other, Person("1", "mallory@example.com"))
        signed_in = await who(client)

    assert signed_in == "mallory@example.com"
    assert len(provider_id(other.issuer)) <= 32  # NeoZen's column
