"""The dashboard, over HTTP."""

from __future__ import annotations

from datetime import timedelta

import pytest
from litestar.testing import AsyncTestClient
from sqlalchemy import select

from passerby.db import utcnow
from passerby.liveness.models import Incident, LivenessCheck
from passerby.projects.models import Site
from passerby.reporting.models import Goal, GoalKind
from passerby.web.ui import MENU_PROJECTS
from tests.c_e2e.conftest import add_visit, make_project

pytestmark = pytest.mark.anyio


async def test_dashboard_requires_auth(litestar_app) -> None:
    async with AsyncTestClient(app=litestar_app) as client:
        response = await client.get("/dashboard/")

    assert response.status_code == 401


async def test_dashboard_rejects_an_invalid_session(litestar_app) -> None:
    async with AsyncTestClient(
        app=litestar_app, cookies={"aa_session": "invalid_session_cookie"}
    ) as client:
        response = await client.get("/dashboard/")

    assert response.status_code == 401


async def test_dashboard_lists_the_users_projects(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    make_project(db_session, owner, "lab.example.com", name="Lab")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.get("/dashboard/")

    assert response.status_code == 200
    assert "Lab" in response.text


async def test_projects_are_listed_by_name_whatever_the_case(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    make_project(db_session, owner, "b.example.com", name="Beta")
    make_project(db_session, owner, "a.example.com", name="alpha")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.get("/dashboard/")

    page = response.text
    assert page.index(">alpha<") < page.index(">Beta<")


async def test_the_menu_lists_starred_projects_first(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    make_project(db_session, owner, "a.example.com", name="alpha")
    beta = make_project(db_session, owner, "b.example.com", name="Beta")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        await client.post(f"/projects/{beta.id}/star")
        response = await client.get("/dashboard/")

    menu = response.text.split('id="content"')[0]
    assert menu.index(">Beta<") < menu.index(">alpha<")


async def test_more_projects_opens_those_the_menu_leaves_out(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    starred = make_project(db_session, owner, "s.example.com", name="Starred")
    for i in range(MENU_PROJECTS - 1):
        make_project(db_session, owner, f"p{i}.example.com", name=f"Other {i}")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        few = await client.get("/dashboard/")
        make_project(db_session, owner, "last.example.com", name="Other last")
        await client.post(f"/projects/{starred.id}/star")
        many = await client.get("/dashboard/")

    assert 'id="more-projects"' not in few.text  # all fit: all in the menu
    menu, panel = many.text.split('id="more-projects"')
    assert ">Starred<" in menu
    assert ">Other 0<" not in menu
    assert 'href="#more-projects"' in menu
    assert ">Other 0<" in panel.split('id="content"')[0]


async def test_a_project_with_several_sites_lists_them(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "*.example.com", name="Lab")
    add_visit(db_session, project, "a.example.com", "/")
    add_visit(db_session, project, "b.example.com", "/")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.get("/dashboard/")

    page = response.text
    assert "2 sites" in page
    assert f'href="/projects/{project.id}/?range=7d&amp;site=a.example.com"' in page
    assert page.count(f'data-aa-row-of="sites-{project.id}" hidden') == 2


async def test_a_silent_project_is_marked(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    """Its row says so, over the overview's period."""
    project = make_project(db_session, owner, "quiet.example.com", name="Quiet")
    add_visit(db_session, project, "quiet.example.com", "/", ago=timedelta(days=3))

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.get("/dashboard/")
        today = await client.get("/dashboard/?range=today")

    # An icon, which says it in its tip and leads to the report.
    assert 'aria-label="No traffic for 3 days"' in response.text
    assert "<strong>No traffic" not in response.text
    # Without a visit in the period, when it had its last.
    assert "Last visit " not in response.text
    assert "Last visit " in today.text


def order(html: str, *names: str) -> list[str]:
    """The names, in the order the page shows them."""
    return sorted(names, key=lambda name: html.index(f"<strong>{name}</strong>"))


async def test_star_a_project(litestar_app, db_session, owner, owner_cookies) -> None:
    """Starred on its page; first on the overview, whatever the order, or
    alone with the starred switch."""
    big = make_project(db_session, owner, "big.example.com", name="Big")
    small = make_project(db_session, owner, "small.example.com", name="Small")
    for host in ("a", "b", "c"):  # a site each, as add_visit makes one
        add_visit(db_session, big, f"{host}.big.example.com", "/")
    page = f"/projects/{small.id}/"

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        before = await client.get("/dashboard/?range=7d")
        starred = await client.post(
            page + "star", data={"next": page + "?range=7d"}, follow_redirects=False
        )
        report = await client.get(page)
        after = await client.get("/dashboard/?range=7d")
        only = await client.get("/dashboard/?range=7d&starred=1")
        elsewhere = await client.post(
            page + "star", data={"next": "https://evil"}, follow_redirects=False
        )
        unstarred = await client.get("/dashboard/?range=7d")

    assert order(before.text, "Big", "Small") == ["Big", "Small"]
    assert starred.headers["location"] == page + "?range=7d"
    assert 'aria-pressed="true"' in report.text
    assert order(after.text, "Big", "Small") == ["Small", "Big"]
    assert 'title="Starred"' in after.text
    assert "<strong>Small</strong>" in only.text
    assert "<strong>Big</strong>" not in only.text
    assert elsewhere.headers["location"] == page  # never off the project
    assert order(unstarred.text, "Big", "Small") == ["Big", "Small"]


async def test_sort_by_a_column(litestar_app, db_session, owner, owner_cookies) -> None:
    big = make_project(db_session, owner, "big.example.com", name="Big")
    make_project(db_session, owner, "small.example.com", name="Small")
    add_visit(db_session, big, "big.example.com", "/")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        by_visits = await client.get("/dashboard/?range=7d")
        reversed_ = await client.get("/dashboard/?range=7d&sort=-visits")
        by_name = await client.get("/dashboard/?range=7d&sort=-name")
        by_views = await client.get("/dashboard/?range=7d&sort=-pageviews")
        nonsense = await client.get("/dashboard/?range=7d&sort=drop table")

    assert order(by_visits.text, "Big", "Small") == ["Big", "Small"]
    assert 'aria-sort="descending"' in by_visits.text
    assert "sort=-visits" in by_visits.text  # its title reverses it
    assert order(reversed_.text, "Big", "Small") == ["Small", "Big"]
    assert order(by_name.text, "Big", "Small") == ["Small", "Big"]
    assert order(by_views.text, "Big", "Small") == ["Small", "Big"]
    assert nonsense.status_code == 200


async def test_the_chart_and_trends_follow_the_period(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    """Per hour over a day, per day over a week: on the chart of all the
    projects, and on each one's trend."""
    project = make_project(db_session, owner, "lab.example.com", name="Lab")
    add_visit(db_session, project, "lab.example.com", "/")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        day = (await client.get("/dashboard/?range=24h")).text
        week = (await client.get("/dashboard/?range=7d")).text

    assert "Visits per hour to all projects, last 24 hours" in day
    assert "Visits per hour; dashed, the period before" in day
    assert "Visits per day to all projects, last 7 days" in week
    assert "data-aa-chart" in week


async def test_the_usual_range_once_there_are_weeks_to_take_it_from(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "*.lab.example.com", name="Lab")
    add_visit(db_session, project, "a.lab.example.com", "/", ago=timedelta(days=8))

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        one_week = (await client.get("/dashboard/?range=7d")).text
        add_visit(db_session, project, "b.lab.example.com", "/", ago=timedelta(days=15))
        db_session.commit()
        two_weeks = (await client.get("/dashboard/?range=7d")).text

    assert "Usual range" not in one_week
    assert "Usual range: the same day in the 4 weeks before" in two_weeks


async def test_compared_with_a_year_earlier_or_nothing(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    """As chosen, and remembered, as on a report."""
    project = make_project(db_session, owner, "lab.example.com", name="Lab")
    add_visit(db_session, project, "lab.example.com", "/")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        year = (await client.get("/dashboard/?compare=year")).text
        remembered = (await client.get("/dashboard/")).text
        nothing = (await client.get("/dashboard/?compare=none")).text

    assert "Last 7 days, compared with a year earlier." in year
    assert "Last 7 days, compared with a year earlier." in remembered
    assert "Last 7 days. Click" in nothing
    assert "sort=change" not in nothing


async def test_the_overview_as_csv(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    """A line per project, and per site of one with several."""
    lab = make_project(db_session, owner, "*.lab.example.com", name="Lab")
    for host in ("a", "b"):
        add_visit(db_session, lab, f"{host}.lab.example.com", "/")
    make_project(db_session, owner, "quiet.example.com", name="Quiet")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        page = (await client.get("/dashboard/")).text
        response = await client.get("/dashboard/csv?range=7d")

    assert 'href="csv?range=7d' in page
    assert "overview.csv" in response.headers["content-disposition"]
    lines = response.text.lstrip("\ufeff").splitlines()
    assert lines[0] == (
        "Project,Site,Visits,"
        '"Visits, the period before",'
        "Page views,Pages per visit,Bounce rate (%),Average duration (s),Alerts"
    )
    assert lines[1].startswith("Lab,,2,0,2,1,100,")
    assert lines[2].startswith("Lab,a.lab.example.com,1,0,1,1,100,")
    assert lines[4].startswith("Quiet,,0,0,0,,,,")


async def test_the_uptime_of_watched_sites(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    """A dot in the worst site's tone, the lowest availability; each site
    on its own row and in the tip; a column only when a site is watched."""
    lab = make_project(db_session, owner, "*.lab.example.com", name="Lab")
    for host in ("a", "b"):
        add_visit(db_session, lab, f"{host}.lab.example.com", "/")
    make_project(db_session, owner, "quiet.example.com", name="Quiet")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        unwatched = (await client.get("/dashboard/")).text

    now = utcnow()
    sites = {
        s.hostname: s
        for s in db_session.scalars(select(Site).where(Site.project_id == lab.id))
    }
    for hostname, results in [
        ("a.lab.example.com", [True, True]),
        ("b.lab.example.com", [True, False, False, False]),
    ]:
        site = sites[hostname]
        site.liveness_url = f"https://{hostname}/"
        for minutes, ok in enumerate(results):
            db_session.add(
                LivenessCheck(
                    site_id=site.id,
                    checked_at=now - timedelta(minutes=5 * (len(results) - minutes)),
                    ok=ok,
                    reason="" if ok else "HTTP 502 Bad Gateway",
                )
            )
    db_session.add(
        Incident(
            site_id=sites["b.lab.example.com"].id,
            started_at=now - timedelta(minutes=15),
            reason="HTTP 502 Bad Gateway",
        )
    )
    db_session.commit()

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        page = (await client.get("/dashboard/")).text
        csv = (await client.get("/dashboard/csv")).text.lstrip("﻿").splitlines()

    assert ">Uptime</th>" not in unwatched
    assert ">Uptime</th>" in page
    assert 'class="abl-tip abl-status abl-tone-danger"' in page  # the project
    assert (
        "a.lab.example.com: up, 100.00% over 30 days. b.lab.example.com: down since"
        in page
    )
    assert "25.00%" in page  # the lowest, b's: one check of four answered
    assert 'class="abl-tip abl-status abl-tone-success"' in page  # a's row
    assert "Average duration (s),Uptime over 30 days (%),Alerts" in csv[0]
    assert csv[1].split(",")[-2] == "25"  # Lab, then its sites
    assert csv[2].split(",")[-2] == "100"
    assert csv[4].split(",")[-2] == ""  # Quiet watches nothing


async def test_conversions_of_projects_with_goals(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    """A column once a project has a goal: its visits that reached one, and
    their share of its visits."""
    shop = make_project(db_session, owner, "*.shop.example.com", name="Shop")
    add_visit(db_session, shop, "a.shop.example.com", "/pricing")
    add_visit(db_session, shop, "b.shop.example.com", "/")
    make_project(db_session, owner, "quiet.example.com", name="Quiet")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        without = (await client.get("/dashboard/")).text

    db_session.add(Goal(project_id=shop.id, kind=GoalKind.PAGE, value="/pricing"))
    db_session.commit()

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        page = (await client.get("/dashboard/?sort=conversions")).text
        csv = (await client.get("/dashboard/csv")).text.lstrip("﻿").splitlines()

    assert "Conversions" not in without
    assert "sort=-conversions" in page  # sorted by it, the other way next
    assert '1 <span class="abl-muted">50.0%</span>' in page
    assert "Average duration (s),Conversions,Alerts" in csv[0]
    assert [line.split(",")[0] for line in csv[1:]] == ["Shop", "Shop", "Shop", "Quiet"]
    assert [line.split(",")[-2] for line in csv[1:]] == ["1", "", "", ""]
