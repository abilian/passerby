"""The report's tables in full, and a page's flow, as CSV: for the owner,
viewers and share links, with what the pages show."""

from __future__ import annotations

import csv
import io
from datetime import timedelta

import pytest
from litestar.testing import AsyncTestClient
from sqlalchemy import update

from passerby.reporting.stats import MIN_VISITS
from passerby.sharing.models import ShareLink
from passerby.tracking.models import Event
from tests.c_e2e.conftest import add_visit, make_project

pytestmark = pytest.mark.anyio


def rows(response) -> list[list[str]]:
    assert response.headers["content-type"].startswith("text/csv")
    assert response.text.startswith("\ufeff")  # for Excel: UTF-8
    return list(csv.reader(io.StringIO(response.text.removeprefix("\ufeff"))))


async def test_a_table_in_full(litestar_app, db_session, owner, owner_cookies) -> None:
    """Every row, its share and the compared period's count; search and
    filters apply; values as stored."""
    project = make_project(db_session, owner, "*.example.com")
    for host, path, country in [
        ("a", "/pricing", "FR"),
        ("b", "/pricing", "FR"),
        ("c", "/about", "DE"),
    ]:
        add_visit(db_session, project, f"{host}.example.com", path, country=country)
    add_visit(db_session, project, "d.example.com", "/pricing", ago=timedelta(days=10))
    p = f"/projects/{project.id}/details"

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        page = await client.get(f"{p}/pages/?range=7d")
        pages = await client.get(f"{p}/pages/csv?range=7d")
        searched = await client.get(f"{p}/pages/csv?range=7d&q=PRIC")
        countries = await client.get(f"{p}/countries/csv?range=7d&page=%2Fpricing")
        # Kept for the next pages, as the report's choice is.
        without = await client.get(f"{p}/pages/csv?range=7d&compare=none")

    assert 'href="csv?range=7d" download>' in page.text
    assert 'filename="pages-' in pages.headers["content-disposition"]
    assert rows(pages) == [
        ["Page", "Page views", "Share (%)", "The period before"],
        ["/pricing", "2", "66.7", "1"],
        ["/about", "1", "33.3", "0"],
    ]
    assert [row[0] for row in rows(searched)] == ["Page", "/pricing"]
    assert rows(without)[0] == ["Page", "Page views", "Share (%)"]
    assert rows(countries)[1:] == [["FR", "2", "100.0", "0"]]


async def test_the_engagement_table(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "example.com")
    add_visit(db_session, project, "example.com", "/slow")
    db_session.execute(update(Event).values(lcp_ms=4500, scroll=60))
    db_session.commit()

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.get(f"/projects/{project.id}/details/engagement/csv")

    header, row = rows(response)
    assert header[:4] == ["Page", "Page views", "Median time (s)", "Median scroll (%)"]
    assert row[:3] == ["/slow", "1", ""]  # no heartbeat: no time
    assert (row[3], row[4]) == ("60", "4500")


async def test_a_consent_exempt_csv_holds_back_what_its_page_does(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "*.example.com")
    project.consent_exempt = True
    for i in range(MIN_VISITS):
        add_visit(db_session, project, f"h{i}.example.com", "/")
    add_visit(db_session, project, "rare.example.com", "/rare")
    db_session.commit()

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.get(f"/projects/{project.id}/details/pages/csv")

    # The week before had no visit: zero is about nobody, and shown.
    assert rows(response)[1:] == [["/", str(MIN_VISITS), "90.9", "0"]]


async def test_a_flow_and_a_shared_table(litestar_app, db_session, owner) -> None:
    project = make_project(db_session, owner, "example.com")
    add_visit(db_session, project, "example.com", "/pricing", referrer_host="ref.org")
    db_session.add(ShareLink(project_id=project.id, token="t0ken", label=""))
    db_session.commit()

    async with AsyncTestClient(app=litestar_app) as client:
        flow = await client.get("/share/t0ken/flow/csv?page=%2Fpricing")
        shared = await client.get("/share/t0ken/details/pages/csv")
        flow_page = await client.get("/share/t0ken/flow/?page=%2Fpricing")

    assert rows(flow) == [
        ["Direction", "Kind", "Value", "Views", "Share (%)"],
        ["came from", "entry", "ref.org", "1", "100.0"],
        ["went to", "exit", "", "1", "100.0"],
    ]
    assert rows(shared)[1][0] == "/pricing"
    assert shared.headers["x-robots-tag"] == "noindex"
    assert 'href="csv?range=30d&amp;page=%2Fpricing" download>' in flow_page.text
