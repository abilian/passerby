"""The account page: password and API token, over HTTP."""

from __future__ import annotations

import re

import pytest
from litestar.testing import AsyncTestClient
from pwdlib.hashers.argon2 import Argon2Hasher

from passerby.accounts.models import User, user_with_email
from tests.c_e2e.conftest import as_device

pytestmark = pytest.mark.anyio


def stored(db_session, email: str = "owner@example.com") -> User:
    db_session.expire_all()
    return db_session.scalars(user_with_email(email)).one()


async def test_the_account_page(litestar_app, owner_cookies) -> None:
    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.get("/account/")

    assert response.status_code == 200
    assert "owner@example.com" in response.text
    assert "No token: the API is closed to you." in response.text


async def test_change_the_password(litestar_app, db_session, owner_cookies) -> None:
    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.post(
            "/account/password",
            data={
                "current": "owner-password",
                "new": "a new long password",
                "again": "a new long password",
            },
        )

    assert "Your password is changed; other devices are signed out." in response.text
    assert stored(db_session).check_password("a new long password")


@pytest.mark.parametrize(
    ("current", "new", "again", "message"),
    [
        ("wrong", "a new long password", "a new long password", "is wrong"),
        ("owner-password", "short", "short", "10 characters at least"),
        ("owner-password", "a new long password", "another one", "differ"),
    ],
)
async def test_a_refused_password_change(
    litestar_app, db_session, owner_cookies, current, new, again, message
) -> None:
    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.post(
            "/account/password", data={"current": current, "new": new, "again": again}
        )

    assert response.status_code == 400
    assert message in response.text
    assert stored(db_session).check_password("owner-password")


TOKEN = re.compile(r'aria-label="Your new API token">([^<]+)<')


async def api_me(client: AsyncTestClient, token: str) -> int:
    as_device(client, {})  # the token alone
    response = await client.get(
        "/api/v1/me", headers={"Authorization": f"Bearer {token}"}
    )
    return response.status_code


async def test_issue_then_revoke_a_token(litestar_app, owner_cookies) -> None:
    async with AsyncTestClient(app=litestar_app) as client:
        as_device(client, owner_cookies)
        issued = await client.post("/account/token")
        [token] = TOKEN.findall(issued.text)
        page = await client.get("/account/")
        works = await api_me(client, token)
        as_device(client, owner_cookies)
        await client.post("/account/token/revoke")
        revoked = await api_me(client, token)

    assert works == 200
    assert token not in page.text  # shown once
    assert "A token that only reads is active" in page.text
    assert revoked == 401


async def test_a_token_that_writes(litestar_app, db_session, owner_cookies) -> None:
    async with AsyncTestClient(app=litestar_app) as client:
        as_device(client, owner_cookies)
        await client.post("/account/token", data={"writes": "on"})
        page = await client.get("/account/")

    assert "A token that writes is active" in page.text


async def test_a_new_token_replaces_the_old(litestar_app, owner_cookies) -> None:
    async with AsyncTestClient(app=litestar_app) as client:
        as_device(client, owner_cookies)
        [old] = TOKEN.findall((await client.post("/account/token")).text)
        [new] = TOKEN.findall((await client.post("/account/token")).text)
        with_old = await api_me(client, old)
        with_new = await api_me(client, new)

    assert with_old == 401
    assert with_new == 200


async def test_a_new_password_signs_out_other_devices(
    litestar_app, owner_cookies
) -> None:
    async with AsyncTestClient(app=litestar_app) as client:
        as_device(client, owner_cookies)
        await client.post(
            "/account/password",
            data={
                "current": "owner-password",
                "new": "a new long password",
                "again": "a new long password",
            },
        )
        still_here = await client.get("/dashboard/")  # with the fresh cookie
        as_device(client, owner_cookies)  # elsewhere, with the old one
        out = await client.get("/dashboard/")

    assert still_here.status_code == 200
    assert out.status_code == 401


async def test_a_session_for_the_old_password_ends(
    litestar_app, db_session, owner_cookies
) -> None:
    """A sign-in that checked the old password while it changed opens its
    session after the change ended the others: it ends with that password."""
    user = stored(db_session)
    user.set_password("changed meanwhile, elsewhere")
    db_session.commit()

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.get("/dashboard/")

    assert response.status_code == 401


async def test_a_sign_in_that_rehashes_keeps_its_session(
    litestar_app, db_session, owner
) -> None:
    """A hash made with weaker parameters is rewritten at sign-in: the
    session stands for the new one."""
    weak = Argon2Hasher(time_cost=1, memory_cost=8192, parallelism=1)
    weak_hash = owner.subject.hashed_password = weak.hash("owner-password")
    db_session.commit()

    async with AsyncTestClient(app=litestar_app) as client:
        await client.post(
            "/auth/login",
            data={"email": "owner@example.com", "password": "owner-password"},
        )
        response = await client.get("/dashboard/")

    assert stored(db_session).subject.hashed_password != weak_hash
    assert response.status_code == 200


async def test_sign_out_other_devices(litestar_app, owner_cookies) -> None:
    async with AsyncTestClient(app=litestar_app) as client:
        as_device(client, owner_cookies)
        done = await client.post("/account/sessions/end")
        still_here = await client.get("/dashboard/")
        as_device(client, owner_cookies)
        out = await client.get("/dashboard/")

    assert "Every other device is signed out." in done.text
    assert still_here.status_code == 200
    assert out.status_code == 401
