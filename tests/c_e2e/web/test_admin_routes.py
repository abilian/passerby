"""The administration of users and filtering rules, over HTTP."""

from __future__ import annotations

import re

import pytest
from litestar.testing import AsyncTestClient
from sqlalchemy import select

from passerby.accounts.models import User, user_with_email
from passerby.accounts.roles import Role
from passerby.filtering.models import (
    BlockedCountry,
    ExcludedReason,
    HostingNetwork,
    SpamReferrer,
)
from passerby.tracking.models import Visit
from tests.c_e2e.conftest import add_visit, as_device, make_project

pytestmark = pytest.mark.anyio

PASSWORD = re.compile(r'aria-label="Password of [^"]+">([^<]+)<')


def stored(db_session, email: str) -> User:
    db_session.expire_all()
    return db_session.scalars(user_with_email(email)).one()


async def signs_in(client: AsyncTestClient, email: str, password: str) -> bool:
    as_device(client, {})
    response = await client.post(
        "/auth/login",
        data={"email": email, "password": password},
        follow_redirects=False,
    )
    return response.status_code in {302, 303}


async def test_only_administrators(litestar_app, owner_cookies) -> None:
    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        page = await client.get("/admin/users/")
        overview = await client.get("/dashboard/")

    assert page.status_code == 403
    assert 'href="/admin/users/"' not in overview.text


async def test_the_list_of_users(litestar_app, owner, admin_cookies) -> None:
    async with AsyncTestClient(app=litestar_app, cookies=admin_cookies) as client:
        response = await client.get("/admin/users/")

    assert response.status_code == 200
    assert "owner@example.com" in response.text
    assert ">you<" in response.text
    assert 'href="/admin/users/"' in response.text  # in the menu


async def test_create_a_user_with_a_password_shown_once(
    litestar_app, db_session, admin_cookies
) -> None:
    async with AsyncTestClient(app=litestar_app, cookies=admin_cookies) as client:
        response = await client.post(
            "/admin/users/", data={"email": "New@Example.com", "superuser": "on"}
        )
        later = await client.get("/admin/users/")
        [password] = PASSWORD.findall(response.text)
        assert await signs_in(client, "new@example.com", password)

    new = stored(db_session, "new@example.com")
    assert new.username == "new"
    assert new.is_superuser
    assert password not in later.text


async def test_a_user_who_exists_already(litestar_app, owner, admin_cookies) -> None:
    async with AsyncTestClient(app=litestar_app, cookies=admin_cookies) as client:
        response = await client.post(
            "/admin/users/", data={"email": "owner@example.com"}
        )

    assert response.status_code == 400
    assert "already exists" in response.text


async def test_reset_a_password(litestar_app, owner, admin_cookies) -> None:
    async with AsyncTestClient(app=litestar_app, cookies=admin_cookies) as client:
        response = await client.post(f"/admin/users/{owner.id}/password")
        [password] = PASSWORD.findall(response.text)
        assert await signs_in(client, "owner@example.com", password)
        assert not await signs_in(client, "owner@example.com", "owner-password")


async def test_deactivate_then_reactivate(
    litestar_app, db_session, owner, owner_cookies, admin_cookies
) -> None:
    async with AsyncTestClient(app=litestar_app) as client:
        as_device(client, admin_cookies)
        await client.post(f"/admin/users/{owner.id}/deactivate")
        as_device(client, owner_cookies)
        while_deactivated = await client.get("/dashboard/")
        as_device(client, admin_cookies)
        await client.post(f"/admin/users/{owner.id}/reactivate")
        as_device(client, owner_cookies)
        after = await client.get("/dashboard/")
        as_device(client, {})
        signed_in_again = await client.post(
            "/auth/login",
            data={"email": "owner@example.com", "password": "owner-password"},
            follow_redirects=False,
        )

    assert while_deactivated.status_code == 401
    # Deactivating ended the account's sessions: it signs in again.
    assert after.status_code == 401
    assert signed_in_again.headers["location"] == "/dashboard/"


async def test_promote_then_demote(
    litestar_app, db_session, owner, admin_cookies
) -> None:
    async with AsyncTestClient(app=litestar_app, cookies=admin_cookies) as client:
        await client.post(f"/admin/users/{owner.id}/promote")
        promoted = stored(db_session, "owner@example.com")
        assert (promoted.is_superuser, promoted.is_staff) == (True, True)
        await client.post(f"/admin/users/{owner.id}/demote")

    demoted = stored(db_session, "owner@example.com")
    assert (demoted.is_superuser, demoted.is_staff) == (False, False)


@pytest.mark.parametrize("action", ["deactivate", "demote", "password"])
async def test_never_on_oneself(litestar_app, admin, admin_cookies, action) -> None:
    async with AsyncTestClient(app=litestar_app, cookies=admin_cookies) as client:
        response = await client.post(f"/admin/users/{admin.id}/{action}")

    assert response.status_code == 403


async def test_an_unknown_action(litestar_app, owner, admin_cookies) -> None:
    async with AsyncTestClient(app=litestar_app, cookies=admin_cookies) as client:
        response = await client.post(f"/admin/users/{owner.id}/explode")

    assert response.status_code == 400


async def test_instance_health(litestar_app, admin_cookies) -> None:
    async with AsyncTestClient(app=litestar_app, cookies=admin_cookies) as client:
        response = await client.get("/admin/health/")

    assert response.status_code == 200
    for name in (
        "Collection",
        "GeoIP countries",
        "Daily salts",
        "Database schema",
        "Consent exemption",
    ):
        assert name in response.text
    assert 'href="/admin/health/"' in response.text  # in the menu


async def test_instance_health_is_for_staff(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        as_user = await client.get("/admin/health/")
        owner.grant(Role.STAFF)
        db_session.commit()
        as_staff = await client.get("/admin/health/")
        users = await client.get("/admin/users/")

    assert as_user.status_code == 403
    assert as_staff.status_code == 200
    assert 'href="/admin/users/"' not in as_staff.text  # administrators only
    assert users.status_code == 403


async def test_a_reset_password_signs_the_user_out(
    litestar_app, owner, owner_cookies, admin_cookies
) -> None:
    async with AsyncTestClient(app=litestar_app) as client:
        as_device(client, admin_cookies)
        await client.post(f"/admin/users/{owner.id}/password")
        as_device(client, owner_cookies)
        response = await client.get("/dashboard/")

    assert response.status_code == 401


def hosting_networks(db_session) -> list[tuple[int, str]]:
    db_session.expire_all()
    return list(db_session.execute(select(HostingNetwork.asn, HostingNetwork.org)))


async def test_add_then_remove_a_hosting_network(
    litestar_app, db_session, admin_cookies
) -> None:
    async with AsyncTestClient(app=litestar_app, cookies=admin_cookies) as client:
        await client.post(
            "/admin/rules/networks/", data={"asn": "AS200651", "org": "FlokiNET"}
        )
        await client.post("/admin/rules/networks/", data={"asn": "200651"})  # once
        page = await client.get("/admin/rules/")
        added = hosting_networks(db_session)
        await client.post("/admin/rules/networks/200651/remove")

    assert added == [(200651, "FlokiNET")]
    assert "AS200651" in page.text
    assert hosting_networks(db_session) == []


async def test_a_bad_network_number(litestar_app, db_session, admin_cookies) -> None:
    async with AsyncTestClient(app=litestar_app, cookies=admin_cookies) as client:
        response = await client.post("/admin/rules/networks/", data={"asn": "OVH"})

    assert response.status_code == 400
    assert "Not a network number" in response.text
    assert hosting_networks(db_session) == []


async def test_hosting_networks_are_for_administrators(
    litestar_app, owner_cookies
) -> None:
    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        page = await client.get("/admin/rules/")
        added = await client.post("/admin/rules/networks/", data={"asn": "200651"})

    assert page.status_code == added.status_code == 403


async def test_leave_a_network_out_of_every_project(
    litestar_app, db_session, admin, admin_cookies
) -> None:
    """From a project's filtering page, which re-applies the rules to it."""
    project = make_project(db_session, admin, "example.com")
    add_visit(db_session, project, "example.com", "/", asn=200651, asn_org="FlokiNET")

    async with AsyncTestClient(app=litestar_app, cookies=admin_cookies) as client:
        before = await client.get(f"/projects/{project.id}/filtering/?range=7d")
        response = await client.post(
            f"/projects/{project.id}/filtering/networks/",
            data={"range": "7d", "asn": "200651", "org": "FlokiNET", "everywhere": "1"},
        )

    assert "Leave out of every project" in before.text
    assert "left out of every project's reports" in response.text
    assert hosting_networks(db_session) == [(200651, "FlokiNET")]
    assert db_session.get_one(type(project), project.id).excluded_asns == ""
    visit = db_session.scalars(select(Visit)).one()
    assert visit.excluded_reason == ExcludedReason.DATACENTER


def instance_lists(db_session) -> tuple[list[str], list[str]]:
    db_session.expire_all()
    countries = list(db_session.scalars(select(BlockedCountry.code)))
    domains = list(db_session.scalars(select(SpamReferrer.domain)))
    return sorted(countries), sorted(domains)


async def test_block_countries_and_referrers_for_every_project(
    litestar_app, db_session, admin_cookies
) -> None:
    async with AsyncTestClient(app=litestar_app, cookies=admin_cookies) as client:
        await client.post("/admin/rules/countries/", data={"codes": "cn, ru"})
        await client.post("/admin/rules/countries/", data={"codes": "CN"})  # once
        await client.post(
            "/admin/rules/referrers/", data={"domain": "https://www.spam.example/x"}
        )
        await client.post("/admin/rules/referrers/", data={"domain": "aocr.org"})
        page = await client.get("/admin/rules/")
        added = instance_lists(db_session)
        await client.post("/admin/rules/countries/RU/remove")
        await client.post("/admin/rules/referrers/spam.example/remove")

    # aocr.org is on the shipped list already: not added again.
    assert added == (["CN", "RU"], ["spam.example"])
    assert "China" in page.text
    assert "spam.example" in page.text
    assert instance_lists(db_session) == (["CN"], [])


@pytest.mark.parametrize(
    ("path", "data", "message"),
    [
        ("countries", {"codes": "XX"}, "Unknown country code"),
        ("referrers", {"domain": "localhost"}, "Not a domain"),
    ],
)
async def test_bad_entries_are_refused(
    litestar_app, db_session, admin_cookies, path, data, message
) -> None:
    async with AsyncTestClient(app=litestar_app, cookies=admin_cookies) as client:
        response = await client.post(f"/admin/rules/{path}/", data=data)

    assert response.status_code == 400
    assert message in response.text
    assert instance_lists(db_session) == ([], [])


async def test_filtering_rules_are_for_administrators(
    litestar_app, owner_cookies
) -> None:
    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        page = await client.get("/admin/rules/")
        added = await client.post("/admin/rules/countries/", data={"codes": "CN"})

    assert page.status_code == added.status_code == 403
