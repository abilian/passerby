"""Requests from other sites (CSRF), and the headers every response carries."""

from __future__ import annotations

import pytest
from litestar.testing import AsyncTestClient
from sqlalchemy import func, select

from passerby.projects.models import ProjectStar
from tests.c_e2e.conftest import make_project

pytestmark = pytest.mark.anyio

HOST = "testserver.local"


def stars(db_session) -> int:
    db_session.expire_all()
    return db_session.scalar(select(func.count()).select_from(ProjectStar))


@pytest.mark.parametrize(
    "headers",
    [
        {"sec-fetch-site": "cross-site"},
        # Another app under the same domain: the Lax cookie goes along.
        {"sec-fetch-site": "same-site"},
        # An older browser: no Sec-Fetch-Site, an Origin that isn't ours.
        {"origin": "https://evil.example"},
        {"origin": "http://[x"},  # not even an address
    ],
)
async def test_a_form_posted_from_another_site_is_refused(
    litestar_app, db_session, owner, owner_cookies, headers
) -> None:
    project = make_project(db_session, owner, "example.com")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.post(f"/projects/{project.id}/star", headers=headers)

    assert response.status_code == 403
    assert response.text == "Cross-site request refused"
    assert stars(db_session) == 0


@pytest.mark.parametrize(
    "headers",
    [
        {"sec-fetch-site": "same-origin"},
        {"origin": f"http://{HOST}"},  # an older browser, on our own page
        {},  # a script: no browser, so no cookie a site could abuse
    ],
)
async def test_our_own_forms_go_through(
    litestar_app, db_session, owner, owner_cookies, headers
) -> None:
    project = make_project(db_session, owner, "example.com")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.post(
            f"/projects/{project.id}/star", headers=headers, follow_redirects=False
        )

    assert response.status_code in {302, 303}
    assert stars(db_session) == 1


async def test_hits_come_from_other_sites(litestar_app) -> None:
    """The tracker's endpoint takes them, as it must."""
    async with AsyncTestClient(app=litestar_app) as client:
        response = await client.post(
            "/t",
            content="{}",
            headers={"sec-fetch-site": "cross-site", "origin": "https://site.example"},
        )

    assert response.status_code == 204


@pytest.mark.parametrize(
    ("method", "path", "headers"),
    [
        ("GET", "/auth/login", {}),  # a page
        ("GET", "/no/such/page/", {"accept": "text/html"}),  # an error page
        ("GET", "/dashboard/", {}),  # a redirect to the login
        ("POST", "/auth/logout", {"sec-fetch-site": "cross-site"}),  # refused
    ],
)
async def test_security_headers_on_every_response(
    litestar_app, method, path, headers
) -> None:
    async with AsyncTestClient(app=litestar_app) as client:
        response = await client.request(
            method, path, headers=headers, follow_redirects=False
        )

    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "same-origin"


async def test_a_token_doesnt_let_a_cross_site_form_through(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    """Browsers attach HTTP Basic credentials to cross-site posts by
    themselves: an Authorization header proves nothing."""
    project = make_project(db_session, owner, "example.com")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.post(
            f"/projects/{project.id}/star",
            headers={"sec-fetch-site": "cross-site", "authorization": "Basic eDp5"},
        )

    assert response.status_code == 403
    assert stars(db_session) == 0
