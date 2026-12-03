"""The public tracking endpoints, over HTTP."""

from __future__ import annotations

import json

import pytest
from litestar.testing import AsyncTestClient
from sqlalchemy import func, select

from passerby.projects.models import Site, UnclaimedHost
from passerby.tracking.models import Event, Visit
from passerby.web.routes.tracker import HIT_RATE_LIMIT, MAX_BODY_BYTES
from tests.c_e2e.conftest import as_device, make_project

pytestmark = pytest.mark.anyio

FIREFOX = "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0"
BROWSER_HEADERS = {
    "user-agent": FIREFOX,
    "accept-language": "fr-FR,fr;q=0.9",
    "content-type": "text/plain;charset=UTF-8",
    "origin": "https://a.lab.example.com",
}


def payload(**overrides: object) -> str:
    body = {
        "url": "https://a.lab.example.com/page",
        "referrer": "",
        "loadTime": 120,
        "webdriver": False,
        "eventId": "e1",
    }
    return json.dumps({**body, **overrides})


def count(db_session, model) -> int:
    db_session.expire_all()
    return db_session.scalar(select(func.count()).select_from(model))


async def test_script_is_served(litestar_app) -> None:
    async with AsyncTestClient(app=litestar_app) as client:
        response = await client.get("/t.js")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/javascript")
    assert "max-age" in response.headers["cache-control"]
    assert "window.abilianAnalytics" in response.text
    assert "/static/t.js" in response.text  # where to read what it does
    # It stores one thing, the visitor's objection, and sets no cookie.
    assert response.text.count("localStorage.setItem(") == 1
    assert response.text.count("setItem(") == 1
    assert "sessionStorage" not in response.text
    assert "document.cookie" not in response.text


async def test_a_hit_is_recorded(litestar_app, db_session, owner) -> None:
    make_project(db_session, owner, "*.lab.example.com")

    async with AsyncTestClient(app=litestar_app) as client:
        response = await client.post("/t", content=payload(), headers=BROWSER_HEADERS)

    assert response.status_code == 204
    assert response.headers["access-control-allow-origin"] == "*"
    assert count(db_session, Visit) == 1
    event = db_session.scalars(select(Event)).one()
    assert event.path == "/page"


async def test_the_opt_out_switch_is_seen(litestar_app, db_session, owner) -> None:
    """A page showing the switch marks its site; pages without it don't
    erase the mark."""
    make_project(db_session, owner, "*.lab.example.com")
    privacy = payload(url="https://a.lab.example.com/privacy", optOutShown=True)

    async with AsyncTestClient(app=litestar_app) as client:
        await client.post("/t", content=privacy, headers=BROWSER_HEADERS)
        await client.post("/t", content=payload(eventId="e2"), headers=BROWSER_HEADERS)

    db_session.expire_all()
    site = db_session.scalars(select(Site)).one()
    assert site.optout_path == "/privacy"
    assert site.optout_seen_at is not None


async def test_heartbeat_then_route_change(litestar_app, db_session, owner) -> None:
    make_project(db_session, owner, "*.lab.example.com")

    async with AsyncTestClient(app=litestar_app) as client:
        await client.post("/t", content=payload(), headers=BROWSER_HEADERS)
        await client.post("/t", content=payload(), headers=BROWSER_HEADERS)
        await client.post(
            "/t",
            content=payload(url="https://a.lab.example.com/spa-route", eventId="e2"),
            headers=BROWSER_HEADERS,
        )

    assert count(db_session, Visit) == 1
    assert count(db_session, Event) == 2


async def test_what_a_page_view_and_its_heartbeats_measure(
    litestar_app, db_session, owner
) -> None:
    """The visit keeps the screen's class and the language; the page view,
    the deepest scroll and the latest vitals, and whether it was not found."""
    make_project(db_session, owner, "*.lab.example.com")
    first = payload(screen="laptop", language="fr-FR", scroll=40, cls=0.02)
    later = payload(scroll=25, lcp=1200, inp=180, cls=0.05, notFound=True)
    forged = payload(eventId="e2", screen="3840x2160", language="<b>", scroll=1e9)

    async with AsyncTestClient(app=litestar_app) as client:
        for body in (first, later, forged):
            await client.post("/t", content=body, headers=BROWSER_HEADERS)

    db_session.expire_all()
    visit = db_session.scalars(select(Visit)).one()
    page, other = db_session.scalars(select(Event).order_by(Event.client_id))
    assert (visit.browser_version, visit.screen, visit.language) == (
        "128",
        "laptop",
        "fr",
    )
    assert (page.scroll, page.lcp_ms, page.inp_ms, page.cls) == (40, 1200, 180, 0.05)
    assert page.not_found
    assert (other.scroll, other.not_found) == (None, False)


@pytest.mark.parametrize("body", ["not json", "[]", "{}"])
async def test_bad_payloads_are_silently_ignored(
    litestar_app, db_session, owner, body: str
) -> None:
    make_project(db_session, owner, "*.lab.example.com")

    async with AsyncTestClient(app=litestar_app) as client:
        response = await client.post("/t", content=body, headers=BROWSER_HEADERS)

    assert response.status_code == 204
    assert count(db_session, Visit) == 0


async def test_unclaimed_hosts_are_counted(litestar_app, db_session) -> None:
    async with AsyncTestClient(app=litestar_app) as client:
        response = await client.post("/t", content=payload(), headers=BROWSER_HEADERS)

    assert response.status_code == 204
    assert count(db_session, UnclaimedHost) == 1
    assert count(db_session, Visit) == 0


async def test_forged_origin_is_dropped(litestar_app, db_session, owner) -> None:
    make_project(db_session, owner, "*.lab.example.com")
    headers = {**BROWSER_HEADERS, "origin": "https://spam.example.org"}

    async with AsyncTestClient(app=litestar_app) as client:
        response = await client.post("/t", content=payload(), headers=headers)

    assert response.status_code == 204
    assert count(db_session, Visit) == 0


async def test_dnt_header_is_respected(litestar_app, db_session, owner) -> None:
    make_project(db_session, owner, "*.lab.example.com")
    headers = {**BROWSER_HEADERS, "sec-gpc": "1"}

    async with AsyncTestClient(app=litestar_app) as client:
        await client.post("/t", content=payload(), headers=headers)

    assert count(db_session, Visit) == 0


async def test_pixel(litestar_app, db_session, owner) -> None:
    make_project(db_session, owner, "*.lab.example.com")
    headers = {
        "user-agent": FIREFOX,
        "accept-language": "fr",
        "referer": "https://a.lab.example.com/",
    }

    async with AsyncTestClient(app=litestar_app) as client:
        response = await client.get("/t.gif", headers=headers)

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/gif"
    assert response.headers["cache-control"] == "no-store"
    assert count(db_session, Visit) == 1


async def test_pixel_without_referer_records_nothing(litestar_app, db_session) -> None:
    async with AsyncTestClient(app=litestar_app) as client:
        response = await client.get("/t.gif")

    assert response.status_code == 200
    assert count(db_session, UnclaimedHost) == 0


async def test_a_custom_event_from_the_tracker_to_the_report(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "*.lab.example.com")
    signup = payload(eventId="e2", event="Signup", props={"plan": "pro", "x": {}})

    async with AsyncTestClient(app=litestar_app) as client:
        await client.post("/t", content=payload(), headers=BROWSER_HEADERS)
        await client.post("/t", content=signup, headers=BROWSER_HEADERS)
        as_device(client, owner_cookies)
        report = await client.get(f"/projects/{project.id}/?range=24h")
        signups = await client.get(f"/projects/{project.id}/?range=24h&event=Signup")

    assert count(db_session, Visit) == 1
    event = db_session.scalars(select(Event).where(Event.name == "Signup")).one()
    assert event.properties == {"plan": "pro"}
    assert "event=Signup" in report.text
    assert "100.0%" in report.text  # the one visit sent it
    assert "Event is <strong>Signup</strong>" in signups.text
    assert "Signup: plan" in signups.text


async def test_an_oversized_hit_is_refused_unread(litestar_app) -> None:
    body = '{"url": "' + "x" * MAX_BODY_BYTES + '"}'

    async with AsyncTestClient(app=litestar_app) as client:
        response = await client.post("/t", content=body, headers=BROWSER_HEADERS)

    assert response.status_code == 413


async def test_one_address_floods_no_more(litestar_app) -> None:
    """A minute's worth of hits from one address, then no more."""
    limit = HIT_RATE_LIMIT.rate_limit[1]

    async with AsyncTestClient(app=litestar_app) as client:
        statuses = [
            (await client.post("/t", content="{}", headers=BROWSER_HEADERS)).status_code
            for _ in range(limit + 1)
        ]

    assert statuses[:limit] == [204] * limit
    assert statuses[limit] == 429
