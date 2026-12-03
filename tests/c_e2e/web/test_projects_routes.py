"""Project pages, over HTTP: create, configure, report, delete."""

from __future__ import annotations

import csv
import io
import re
from datetime import timedelta
from uuid import uuid4

import pytest
from litestar.testing import AsyncTestClient
from sqlalchemy import select, update

from passerby.accounts.models import User
from passerby.accounts.roles import Role
from passerby.db import utcnow
from passerby.filtering.models import ExcludedReason, HostingNetwork, SpamReferrer
from passerby.projects.models import HostPattern, Project, Site, UnclaimedHost
from passerby.reporting import stats
from passerby.reporting.models import Annotation, Funnel, Goal, GoalKind, Segment
from passerby.sharing.models import ShareLink
from passerby.tracking.models import Event, Visit
from tests.c_e2e.conftest import (
    REFUSING_HOOK,
    E2ETestSettings,
    add_user,
    add_visit,
    create_test_app,
    make_project,
)
from tests.images import image
from tests.organizations import give_role

pytestmark = pytest.mark.anyio


# Everything else needs a session (or an API token). Listing the protected
# routes by hand let new ones go untested; this reads them from the app.
PUBLIC = {
    "/",
    "/demo",
    "/health",
    "/favicon.png",
    "/favicon.ico",
    "/t",
    "/t.js",
    "/t.gif",
    "/auth/login",
    "/auth/logout",
    "/auth/oidc",  # signing in, too: test_oidc_sign_in.py
    "/auth/oidc/callback",
    "/auth/demo/{token:str}",  # the link is the key: test_auth_routes.py
    "/static/{file_path:path}",
    "/share/{token:str}",  # the link is the key
    "/invitations/{token:str}",  # accepting asks for the account: test_members.py
    "/share/{token:str}/details/{table:str}",
    "/share/{token:str}/flow",
    "/share/{token:str}/details/{table:str}/csv",
    "/share/{token:str}/flow/csv",
    "/share/{token:str}/unlock",  # the link's password: test_share_routes.py
    "/reports/stop/{token:str}",  # the link is the key: test_mail_routes.py
    "/p/{key:str}",  # public pages, by the owner's choice: test_public_routes.py
    "/p/{key:str}/uptime.svg",
    "/p/{key:str}/visits.svg",
    "/p/{key:str}/card.svg",
}


def protected_routes() -> list[tuple[str, str]]:
    """(method, path) of every route but the public ones and the API docs,
    path parameters filled in."""
    app = create_test_app(E2ETestSettings())
    routes: list[tuple[str, str]] = []
    for route in app.routes:
        if route.path in PUBLIC or route.path.startswith("/docs"):  # API docs
            continue
        path = re.sub(r"\{\w+:uuid\}", str(uuid4()), route.path)
        path = re.sub(r"\{\w+:int\}", "1", path)
        path = re.sub(r"\{\w+:\w+\}", "x", path)
        routes.extend(
            (method, path)
            for method in sorted(route.methods)
            if method not in {"OPTIONS", "HEAD"}
        )
    return routes


def test_the_route_list_is_read() -> None:
    """Guard the guard: the test below must not pass on an empty list."""
    assert ("POST", "/account/password") in protected_routes()


@pytest.mark.parametrize(("method", "path"), protected_routes())
async def test_every_page_requires_auth(litestar_app, method: str, path: str) -> None:
    async with AsyncTestClient(app=litestar_app) as client:
        response = await client.request(method, path)

    assert response.status_code == 401


async def test_create_a_project(litestar_app, db_session, owner_cookies) -> None:
    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.post(
            "/projects/create/",
            data={
                "name": "Lab",
                "patterns": "*.lab.example.com\nwww.example.com",
                "respect_dnt": "on",
                "blocked_countries": "cn",
                "excluded_asns": "as200651, 56655,",
            },
            follow_redirects=False,
        )

    assert response.status_code in {301, 302, 303}
    project = db_session.scalars(select(Project)).one()
    assert response.headers["location"] == f"/projects/{project.id}/"
    assert project.respect_dnt
    assert project.blocked_countries == "CN"
    assert project.excluded_asns == "56655, 200651"
    assert sorted(p.pattern for p in project.host_patterns) == [
        "*.lab.example.com",
        "example.com",
    ]


async def test_invalid_form_is_shown_again_with_the_error(
    litestar_app, db_session, owner_cookies
) -> None:
    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.post(
            "/projects/create/", data={"name": "Lab", "patterns": "not a host!"}
        )

    assert response.status_code == 400
    assert "Not a hostname" in response.text
    assert db_session.scalar(select(Project)) is None


async def test_a_pattern_cannot_be_claimed_twice(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    stranger = User.new("s@example.com", "s")
    db_session.add(stranger)
    db_session.commit()
    make_project(db_session, stranger, "example.com", name="Theirs")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.post(
            "/projects/create/", data={"name": "Mine", "patterns": "example.com"}
        )

    assert response.status_code == 400
    assert "Already claimed" in response.text


async def test_a_pattern_cannot_overlap_another_organizations(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    """The most specific pattern takes a hostname's hits: a narrower one would
    take them from the other organization, and a wider one would be theirs to
    take. Within an organization, it's how its projects share a domain."""
    stranger = add_user(db_session, User.new("s@example.com", "s"))
    make_project(db_session, stranger, "*.b-corp.com", "shop.a-corp.com", name="Theirs")
    make_project(db_session, owner, "*.example.com", name="All")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:

        async def create(patterns: str) -> int:
            data = {"name": "Mine", "patterns": patterns}
            response = await client.post("/projects/create/", data=data)
            return response.status_code

        refused = [await create(p) for p in ("shop.b-corp.com", "*.a-corp.com")]
        # `*.b-corp.com` doesn't match the bare domain.
        allowed = [await create(p) for p in ("b-corp.com", "shop.example.com")]

    assert (refused, allowed) == ([400, 400], [200, 200])


async def test_update_settings(litestar_app, db_session, owner, owner_cookies) -> None:
    project = make_project(db_session, owner, "old.example.com", "keep.example.com")

    settings = f"/projects/{project.id}/settings/"

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        general = await client.post(
            settings,
            data={"name": "Renamed", "patterns": "keep.example.com\nnew.example.com"},
            follow_redirects=False,
        )
        privacy = await client.post(
            settings + "privacy/",
            data={
                "ignored_ips": "10.0.0.0/8",
                "ignored_paths": "/admin/*\nhttps://example.com/preview/*, /admin/*",
                "retention_days": "400",
            },
        )
        not_a_path = await client.post(
            settings + "privacy/", data={"ignored_paths": "admin"}
        )

    assert general.headers["location"] == settings + "?saved=1"
    assert "Saved." in privacy.text  # back on the privacy page
    db_session.expire_all()
    project = db_session.get_one(Project, project.id)
    assert project.name == "Renamed"
    assert not project.respect_dnt  # unticked checkbox
    assert project.ignored_ips == "10.0.0.0/8"
    assert project.ignored_paths == "/admin/*, /preview/*"
    assert project.retention_days == 400
    assert not_a_path.status_code == 400
    assert "write it like /preview/*" in not_a_path.text
    patterns = db_session.scalars(select(HostPattern.pattern)).all()
    assert sorted(patterns) == ["keep.example.com", "new.example.com"]


async def test_failed_update_changes_nothing(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "example.com")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.post(
            f"/projects/{project.id}/settings/privacy/",
            data={"ignored_ips": "x", "retention_days": "400"},
        )

    assert response.status_code == 400
    db_session.expire_all()
    project = db_session.get_one(Project, project.id)
    assert (project.respect_dnt, project.retention_days) == (True, None)


async def test_a_test_of_the_alerts(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    """Sent to the channels saved; a webhook's refusal is shown, not kept."""
    project = make_project(db_session, owner, "example.com")
    project.webhook_url = "https://hooks.example.com/x"
    db_session.commit()
    settings = f"/projects/{project.id}/settings/alerts/"

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        page = await client.get(settings)
        went = await client.post(settings + "test")
        project.webhook_url = f"https://{REFUSING_HOOK}/x"
        db_session.commit()
        refused = await client.post(settings + "test")

    assert "Send a test" in page.text
    assert "The test went to the webhook." in went.text
    assert "The test didn't reach the webhook: Server error &#39;500" in refused.text
    db_session.expire_all()
    assert db_session.get_one(Project, project.id).webhook_error == ""


async def test_a_webhook_for_alerts(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    """Saved from the settings, checked; its last failure shown until a new
    address replaces it."""
    project = make_project(db_session, owner, "example.com")
    settings = f"/projects/{project.id}/settings/alerts/"
    hook = "https://hooks.slack.com/services/T0/B0/x"

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        refused = await client.post(
            settings,
            data={"webhook_url": "ftp://x"},
        )
        await client.post(
            settings,
            data={"webhook_url": hook},
        )
        db_session.expire_all()
        project = db_session.get_one(Project, project.id)
        project.webhook_error, project.webhook_failed_at = (
            "503 Service Unavailable",
            utcnow(),
        )
        db_session.commit()
        failing = await client.get(settings)
        first_secret = project.webhook_secret
        await client.post(
            settings,
            data={"webhook_url": hook + "y"},
        )
        db_session.expire_all()
        project = db_session.get_one(Project, project.id)
        second_secret = project.webhook_secret
        await client.post(settings, data={"webhook_url": ""})

    assert refused.status_code == 400
    assert "A webhook is an http or https address" in refused.text
    assert f'value="{hook}"' in failing.text
    assert "The last post failed" in failing.text
    # Each address its own secret, shown to sign the posts; none without.
    assert first_secret.startswith("whsec_")
    assert first_secret in failing.text
    assert second_secret not in {first_secret, ""}
    assert (project.webhook_url, project.webhook_error) == (hook + "y", "")
    db_session.expire_all()
    assert db_session.get_one(Project, project.id).webhook_secret == ""


async def test_report(litestar_app, db_session, owner, owner_cookies) -> None:
    project = make_project(db_session, owner, "*.example.com")
    add_visit(db_session, project, "a.example.com", "/from-a")
    add_visit(db_session, project, "b.example.com", "/from-b")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        everything = await client.get(f"/projects/{project.id}/")
        one_site = await client.get(f"/projects/{project.id}/?site=b.example.com")
        unknown = await client.get(f"/projects/{project.id}/?site=x.example.com")

    assert everything.status_code == 200
    assert "/from-a" in everything.text
    assert "/from-b" in everything.text
    assert one_site.status_code == 200
    assert "/from-a" not in one_site.text
    assert unknown.status_code == 200
    assert "/from-a" not in unknown.text


async def test_settings_show_the_tracking_code(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "example.com")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.get(f"/projects/{project.id}/settings/tracking/")

    assert response.status_code == 200
    assert '<script defer src="http://testserver.local/t.js"></script>' in (
        response.text.replace("&lt;", "<").replace("&gt;", ">").replace("&#34;", '"')
    )


async def test_visits_page(litestar_app, db_session, owner, owner_cookies) -> None:
    project = make_project(db_session, owner, "example.com")
    add_visit(db_session, project, "example.com", "/")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.get(f"/projects/{project.id}/visits/")

    assert response.status_code == 200
    assert "1 counted visits" in response.text
    assert f'href="/projects/{project.id}/?page=/"' in response.text  # its entry page


async def test_delete_removes_the_data(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "example.com")
    add_visit(db_session, project, "example.com", "/")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.post(
            f"/projects/{project.id}/delete/", follow_redirects=False
        )

    assert response.status_code in {301, 302, 303}
    assert response.headers["location"] == "/dashboard/"
    db_session.expire_all()
    for model in (Project, HostPattern, Site, Visit, Event):
        assert db_session.scalar(select(model)) is None, model


async def test_the_old_list_of_projects_leads_to_the_overview(
    litestar_app, owner_cookies
) -> None:
    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.get("/projects/", follow_redirects=False)

    assert response.headers["location"] == "/dashboard/"


async def test_someone_elses_project_is_not_found(
    litestar_app, db_session, owner_cookies
) -> None:
    stranger = User.new("s@example.com", "s")
    db_session.add(stranger)
    db_session.commit()
    project = make_project(db_session, stranger, "example.com")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.get(f"/projects/{project.id}/")

    assert response.status_code == 404


@pytest.mark.parametrize(
    ("query", "label"),
    [
        ("", "Last 30 days"),
        ("?range=24h", "Last 24 hours"),
        ("?range=yesterday", "Yesterday"),
        ("?range=last-month", 'aria-current="true">Last month<'),
        ("?range=all", "All time"),
        ("?range=custom&start=2026-06-01&end=2026-06-30", "2026-06-01 to 2026-06-30"),
        ("?range=bogus", "Last 30 days"),
        (
            "?range=custom&start=2026-06-30&end=2026-06-01",
            "The period ends before it starts.",
        ),
    ],
)
async def test_report_ranges(
    litestar_app, db_session, owner, owner_cookies, query: str, label: str
) -> None:
    project = make_project(db_session, owner, "example.com")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.get(f"/projects/{project.id}/{query}")

    assert response.status_code == 200
    assert label in response.text


async def test_the_range_chosen_holds_across_projects(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    first = make_project(db_session, owner, "example.com")
    second = make_project(db_session, owner, "example.org")
    current = 'aria-current="true">{}</a>'

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        chosen = await client.get(f"/projects/{first.id}/?range=24h")
        other = await client.get(f"/projects/{second.id}/")
        overview = await client.get("/dashboard/")
        await client.get(
            f"/projects/{first.id}/?range=custom&start=2026-01-01&end=2026-01-02"
        )
        after_custom = await client.get(f"/projects/{second.id}/")

    assert "range=24h" in chosen.headers["set-cookie"]
    assert current.format("24 h") in other.text
    assert current.format("24 h") in overview.text
    assert current.format("24 h") in after_custom.text  # custom dates aren't kept


async def test_the_comparison_chosen(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    """Asked in the address, kept from one project to the next; without
    one, the report has no "before" figures or columns."""
    first = make_project(db_session, owner, "*.example.com")
    add_visit(db_session, first, "a.example.com", "/")
    second = make_project(db_session, owner, "example.org")
    details = f"/projects/{first.id}/details/pages/"

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        year = await client.get(f"/projects/{first.id}/?compare=year")
        other = await client.get(f"/projects/{second.id}/")
        year_details = await client.get(details)
        none = await client.get(f"/projects/{first.id}/?compare=none")
        none_details = await client.get(details)
        wrong = await client.get(f"/projects/{first.id}/?compare=never")

    assert "compare=year" in year.headers["set-cookie"]
    assert "Last 30 days, compared with a year earlier." in year.text
    assert 'aria-current="true">A year earlier, same weekdays<' in other.text
    assert ">A year earlier</th>" in year_details.text
    assert "compare=year" in year_details.text  # its links keep it
    assert "Last 30 days. Click a row" in none.text
    assert "The period before</li>" not in none.text  # no ghost line
    assert "abl-change" not in none.text
    assert ">Change</th>" not in none_details.text
    assert "compared with the period before" in wrong.text


async def test_short_ranges_chart_by_hour(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "example.com")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.get(f"/projects/{project.id}/?range=24h")

    assert "Visits per hour" in response.text


async def test_filtering_page(litestar_app, db_session, owner, owner_cookies) -> None:
    project = make_project(db_session, owner, "example.com")
    add_visit(db_session, project, "example.com", "/")
    bot = db_session.scalars(select(Visit)).one()
    bot.excluded_reason = ExcludedReason.HEADLESS
    db_session.commit()

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.get(f"/projects/{project.id}/filtering/?range=7d")

    assert response.status_code == 200
    assert "headless" in response.text
    assert "Last 7 days" in response.text


@pytest.fixture
def unclaimed(db_session, owner) -> UnclaimedHost:
    owner.grant(Role.STAFF)
    host = UnclaimedHost(hostname="new.lab.example.com", hits=3)
    db_session.add(host)
    db_session.commit()
    db_session.refresh(host)
    return host


async def test_unclaimed_hosts_are_listed_to_staff(
    litestar_app, db_session, owner, unclaimed, owner_cookies
) -> None:
    make_project(db_session, owner, "example.com")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.get("/projects/unclaimed/")

    assert response.status_code == 200
    assert "new.lab.example.com" in response.text
    assert "*.lab.example.com" in response.text


async def test_unclaimed_hosts_are_staff_only(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.get("/projects/unclaimed/")

    assert response.status_code == 403


async def test_attach_an_unclaimed_host(
    litestar_app, db_session, owner, owner_cookies, unclaimed
) -> None:
    project = make_project(db_session, owner, "example.com")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.post(
            f"/projects/unclaimed/{unclaimed.id}/attach/",
            data={"project_id": str(project.id), "pattern": "*.lab.example.com"},
            follow_redirects=False,
        )

    assert response.headers["location"] == f"/projects/{project.id}/settings/"
    db_session.expire_all()
    assert sorted(db_session.scalars(select(HostPattern.pattern))) == [
        "*.lab.example.com",
        "example.com",
    ]
    assert db_session.scalar(select(UnclaimedHost)) is None


async def test_attach_rejects_a_pattern_not_covering_the_host(
    litestar_app, db_session, owner, owner_cookies, unclaimed
) -> None:
    project = make_project(db_session, owner, "example.com")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.post(
            f"/projects/unclaimed/{unclaimed.id}/attach/",
            data={"project_id": str(project.id), "pattern": "*.com"},
            follow_redirects=False,
        )

    assert response.status_code == 400  # the page itself, not its text in a URL
    assert "*.com doesn" in response.text
    db_session.expire_all()
    assert db_session.scalar(select(UnclaimedHost)) is not None


async def test_attach_only_to_ones_own_projects(
    litestar_app, db_session, owner_cookies, unclaimed
) -> None:
    stranger = User.new("s@example.com", "s")
    db_session.add(stranger)
    db_session.commit()
    theirs = make_project(db_session, stranger, "example.org")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.post(
            f"/projects/unclaimed/{unclaimed.id}/attach/",
            data={"project_id": str(theirs.id), "pattern": "new.lab.example.com"},
        )

    assert response.status_code == 404


async def test_dismiss(litestar_app, db_session, owner_cookies, unclaimed) -> None:
    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        await client.post(f"/projects/unclaimed/{unclaimed.id}/dismiss/")

    db_session.expire_all()
    assert db_session.scalar(select(UnclaimedHost)) is None


async def test_filters_in_the_report(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "*.example.com")
    add_visit(db_session, project, "a.example.com", "/from-a")
    add_visit(db_session, project, "b.example.com", "/from-b")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.get(f"/projects/{project.id}/?range=7d&page=%2Ffrom-a")

    page = response.text
    assert response.status_code == 200
    assert "Page is <strong>/from-a</strong>" in page  # the filter chip
    assert "/from-b" not in page
    # Removing the filter keeps the range; changing the range keeps the filter.
    assert 'href="?range=7d"' in page
    assert 'href="?range=24h&amp;page=%2Ffrom-a"' in page
    # Rows link to an added filter.
    assert 'href="?range=7d&amp;page=%2Ffrom-a&amp;site=a.example.com"' in page


async def test_referrals_of_ai_assistants(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "*.example.com")
    add_visit(db_session, project, "a.example.com", "/", referrer_host="chatgpt.com")
    add_visit(
        db_session, project, "b.example.com", "/", referrer_host="ref.example.org"
    )
    report = f"/projects/{project.id}/?range=7d"

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        page = await client.get(report)
        filtered = await client.get(report + "&referrer=AI+assistants")

    assert (
        'href="?range=7d&amp;referrer=AI+assistants">From AI assistants<' in page.text
    )
    assert "Links from AI assistants" in filtered.text
    assert "ref.example.org" not in filtered.text


PNG = image(16)


async def test_upload_and_serve_an_icon(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "example.com")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        upload = await client.post(
            f"/projects/{project.id}/icon/",
            files={"data": ("icon.png", PNG)},
            follow_redirects=False,
        )
        settings = await client.get(f"/projects/{project.id}/settings/")
        [url] = set(
            re.findall(rf"/projects/{project.id}/icon/[0-9a-f]{{16}}", settings.text)
        )
        icon = await client.get(url)

    assert upload.status_code in {302, 303}
    assert "Your image." in settings.text
    assert icon.content == PNG
    assert icon.headers["content-type"] == "image/png"
    assert "sandbox" in icon.headers["content-security-policy"]
    assert icon.headers["x-content-type-options"] == "nosniff"


async def test_an_upload_that_is_not_an_image(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "example.com")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.post(
            f"/projects/{project.id}/icon/",
            files={"data": ("evil.html", b"<script>alert(1)</script>")},
            follow_redirects=False,
        )

    assert response.status_code == 400
    assert "Not an image" in response.text
    assert "icon_error" not in response.headers.get("location", "")


async def test_no_icon_until_there_is_one(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "example.com")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.get(f"/projects/{project.id}/icon/anything")

    assert response.status_code == 404


async def test_someone_elses_icon(litestar_app, db_session, owner_cookies) -> None:
    stranger = User.new("s@example.com", "s")
    db_session.add(stranger)
    db_session.commit()
    theirs = make_project(db_session, stranger, "example.org")
    theirs.icon, theirs.icon_type, theirs.icon_version = PNG, "image/png", "v1"
    db_session.commit()

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.get(f"/projects/{theirs.id}/icon/v1")

    assert response.status_code == 404


async def test_the_chart_draws_page_views_on_request(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "*.example.com")
    add_visit(db_session, project, "a.example.com", "/from-a")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        visits = await client.get(f"/projects/{project.id}/?range=7d")
        pageviews = await client.get(
            f"/projects/{project.id}/?range=7d&metric=pageviews"
        )

    assert "Visits per day" in visits.text
    assert 'href="?range=7d&amp;metric=pageviews"' in visits.text  # the band's link
    assert "Page views per day" in pageviews.text
    # Other links keep the choice.
    assert 'href="?range=24h&amp;metric=pageviews"' in pageviews.text
    assert "1 visit from bots" not in pageviews.text  # nothing left out here
    assert "0 visits from bots" in pageviews.text


@pytest.fixture
def mixed_visits(db_session, owner) -> Project:
    """A project with one counted visit and one left out."""
    project = make_project(db_session, owner, "*.example.com")
    add_visit(db_session, project, "a.example.com", "/counted")
    add_visit(
        db_session, project, "b.example.com", "/bot", excluded=ExcludedReason.BOT_UA
    )
    return project


@pytest.mark.parametrize(
    ("show", "present", "absent"),
    [
        ("all", ["/counted", "/bot"], []),
        ("counted", ["/counted"], ["/bot"]),
        ("", ["/counted"], ["/bot"]),  # unless asked, as the reports count
        ("left-out", ["/bot"], ["/counted"]),
    ],
)
async def test_visit_log_shows_all_counted_or_left_out(
    litestar_app, owner_cookies, mixed_visits, show, present, absent
) -> None:
    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        query = f"?show={show}" if show else ""
        response = await client.get(f"/projects/{mixed_visits.id}/visits/{query}")

    assert response.status_code == 200
    for path in present:
        assert f">{path}<" in response.text
    for path in absent:
        assert f">{path}<" not in response.text


async def test_visit_log_empty_or_all_left_out(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    empty = make_project(db_session, owner, "a.example.com", name="Empty")
    bots = make_project(db_session, owner, "b.example.com", name="Bots")
    add_visit(db_session, bots, "b.example.com", "/", excluded=ExcludedReason.BOT_UA)

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        nothing = await client.get(f"/projects/{empty.id}/visits/")
        left_out = await client.get(f"/projects/{bots.id}/visits/")

    assert "No visits yet" in nothing.text
    assert "No counted visits" in left_out.text


async def test_visit_log_as_csv(litestar_app, owner_cookies, mixed_visits) -> None:
    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        everything = await client.get(
            f"/projects/{mixed_visits.id}/visits.csv?show=all"
        )
        counted = await client.get(f"/projects/{mixed_visits.id}/visits.csv")
        left_out = await client.get(
            f"/projects/{mixed_visits.id}/visits.csv?show=left-out"
        )

    assert everything.headers["content-type"].startswith("text/csv")
    assert 'filename="visits-lab.csv"' in everything.headers["content-disposition"]
    assert everything.text.startswith("\ufeff")  # for Excel: UTF-8
    rows = list(csv.reader(io.StringIO(everything.text[1:])))
    assert rows[0][:4] == ["started_utc", "duration_s", "pages", "entry_page"]
    assert {row[3] for row in rows[1:]} == {"/counted", "/bot"}
    assert {row[-1] for row in rows[1:]} == {"bounce", "bot-ua"}
    assert "visitor" not in rows[0]
    assert "h" not in {cell for row in rows for cell in row}  # the visitor hash
    assert [row[3] for row in csv.reader(io.StringIO(left_out.text))][1:] == ["/bot"]
    assert [row[3] for row in csv.reader(io.StringIO(counted.text))][1:] == ["/counted"]


async def test_someone_elses_visits_as_csv(
    litestar_app, db_session, owner_cookies
) -> None:
    stranger = User.new("s@example.com", "s")
    db_session.add(stranger)
    db_session.commit()
    theirs = make_project(db_session, stranger, "example.org")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.get(f"/projects/{theirs.id}/visits.csv")

    assert response.status_code == 404


async def test_reapply_the_rules_from_the_filtering_page(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "example.com")
    add_visit(db_session, project, "example.com", "/", country="RU")
    project.blocked_countries = "RU"  # blocked after the visit
    db_session.commit()

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.post(
            f"/projects/{project.id}/filtering/reapply/",
            data={"range": "7d"},
            follow_redirects=False,
        )
        page = await client.get(response.headers["location"])

    assert response.headers["location"].endswith("?range=7d&reapplied=1")
    assert "1 visit changed" in page.text
    db_session.expire_all()
    visit = db_session.scalars(
        select(Visit).where(Visit.project_id == project.id)
    ).one()
    assert visit.excluded_reason == ExcludedReason.COUNTRY


async def test_reapply_only_ones_own_project(
    litestar_app, db_session, owner_cookies
) -> None:
    stranger = User.new("s@example.com", "s")
    db_session.add(stranger)
    db_session.commit()
    theirs = make_project(db_session, stranger, "example.org")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.post(
            f"/projects/{theirs.id}/filtering/reapply/", data={"range": "7d"}
        )

    assert response.status_code == 404


async def test_a_bad_network_number_is_refused(
    litestar_app, db_session, owner_cookies
) -> None:
    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.post(
            "/projects/create/",
            data={"name": "Lab", "patterns": "example.com", "excluded_asns": "OVH"},
        )

    assert response.status_code == 400
    assert "Not a network number" in response.text


async def test_a_refused_settings_form_changes_nothing(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    """Not even the fields that were right; the page shows what was sent."""
    project = make_project(db_session, owner, "example.com", name="Lab")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.post(
            f"/projects/{project.id}/settings/privacy/",
            data={"retention_days": "400", "ignored_ips": "x"},
        )

    assert response.status_code == 400
    assert "Invalid IP network list" in response.text
    assert 'value="400"' in response.text
    db_session.expire_all()
    assert db_session.get_one(Project, project.id).retention_days is None


async def test_leave_out_a_counted_network(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "example.com")
    add_visit(
        db_session, project, "example.com", "/", asn=200651, asn_org="FlokiNET Ltd"
    )

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        before = await client.get(f"/projects/{project.id}/filtering/?range=7d")
        response = await client.post(
            f"/projects/{project.id}/filtering/networks/",
            data={"range": "7d", "asn": "200651", "org": "FlokiNET Ltd"},
            follow_redirects=False,
        )
        after = await client.get(response.headers["location"])

    assert "Leave out of this project" in before.text
    assert "Leave out of every project" not in before.text  # administrators only
    assert "AS200651 is now left out of this project's reports." in after.text
    assert "1 visit changed" in after.text
    db_session.expire_all()
    assert db_session.get_one(Project, project.id).excluded_asns == "200651"
    visit = db_session.scalars(select(Visit)).one()
    assert visit.excluded_reason == ExcludedReason.DATACENTER


async def test_only_administrators_leave_a_network_out_everywhere(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "example.com")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.post(
            f"/projects/{project.id}/filtering/networks/",
            data={"range": "7d", "asn": "200651", "everywhere": "1"},
        )

    assert response.status_code == 403
    assert db_session.scalar(select(HostingNetwork)) is None


async def test_leave_out_names_a_network(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "example.com")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.post(
            f"/projects/{project.id}/filtering/networks/",
            data={"range": "7d", "asn": "ASx"},
        )

    assert response.status_code == 400


async def test_mark_a_referrer_as_spam(
    litestar_app, db_session, admin, admin_cookies
) -> None:
    """For every project: on the instance's list, then the period re-applied."""
    project = make_project(db_session, admin, "example.com")
    add_visit(db_session, project, "example.com", "/", referrer_host="spam.example")

    async with AsyncTestClient(app=litestar_app, cookies=admin_cookies) as client:
        before = await client.get(f"/projects/{project.id}/filtering/?range=7d")
        response = await client.post(
            f"/projects/{project.id}/filtering/referrers/",
            data={"range": "7d", "domain": "spam.example"},
            follow_redirects=False,
        )
        after = await client.get(response.headers["location"])

    assert "Mark as spam" in before.text
    assert "spam.example is now on the spam list, for every project." in after.text
    assert "1 visit changed" in after.text
    db_session.expire_all()
    assert db_session.scalars(select(SpamReferrer.domain)).all() == ["spam.example"]
    visit = db_session.scalars(select(Visit)).one()
    assert visit.excluded_reason == ExcludedReason.REFERRER_SPAM


async def test_only_administrators_mark_a_referrer_as_spam(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "example.com")
    add_visit(db_session, project, "example.com", "/", referrer_host="spam.example")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        page = await client.get(f"/projects/{project.id}/filtering/?range=7d")
        response = await client.post(
            f"/projects/{project.id}/filtering/referrers/",
            data={"range": "7d", "domain": "spam.example"},
        )

    assert "spam.example" in page.text
    assert "Mark as spam" not in page.text
    assert response.status_code == 403
    assert db_session.scalar(select(SpamReferrer)) is None


async def test_archive_then_restore(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    active = make_project(db_session, owner, "a.example.com", name="Active")
    project = make_project(db_session, owner, "old.example.com", name="Old")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        await client.post(f"/projects/{project.id}/archive/")
        overview = await client.get("/dashboard/")
        archived = await client.get("/dashboard/?archived=1")
        report = await client.get(f"/projects/{project.id}/")
        await client.post(f"/projects/{project.id}/restore/")
        restored = await client.get("/dashboard/")

    # Archived: out of the overview, but for its Archived view.
    assert f'href="/projects/{active.id}/?range=7d"' in overview.text
    assert f'href="/projects/{project.id}/?range=7d"' not in overview.text
    assert "Archived</a>" in overview.text
    assert f'href="/projects/{project.id}/?range=7d' in archived.text
    assert f'href="/projects/{active.id}/?range=7d' not in archived.text
    assert "This project is archived" in report.text
    # Restored: back in the overview.
    assert f'href="/projects/{project.id}/?range=7d"' in restored.text
    assert "Archived</a>" not in restored.text


async def test_archive_then_restore_a_site(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "*.example.com")
    add_visit(db_session, project, "old.example.com", "/")
    site = db_session.scalars(
        select(Site).where(Site.hostname == "old.example.com")
    ).one()
    stranger = User.new("s@example.com", "s")
    db_session.add(stranger)
    db_session.commit()
    theirs = make_project(db_session, stranger, "*.example.org")
    settings = f"/projects/{project.id}/settings/"

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        archived = await client.post(
            f"/projects/{project.id}/sites/{site.id}/archive/", follow_redirects=False
        )
        page = await client.get(settings)
        report = await client.get(f"/projects/{project.id}/?range=7d")
        db_session.refresh(site)
        archived_at = site.archived_at
        not_theirs = await client.post(
            f"/projects/{theirs.id}/sites/{site.id}/restore/"
        )
        await client.post(f"/projects/{project.id}/sites/{site.id}/restore/")
        db_session.refresh(site)

    assert archived.headers["location"] == settings + "#sites"
    assert archived_at is not None
    assert 'aria-label="Restore old.example.com"' in page.text
    assert ">old.example.com<" in report.text  # its history stays
    assert not_theirs.status_code == 404
    assert site.archived_at is None


async def test_a_consent_exempt_project_has_no_visit_log(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "*.example.com")
    project.consent_exempt = True
    db_session.commit()

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        report = await client.get(f"/projects/{project.id}/")
        log = await client.get(f"/projects/{project.id}/visits/")
        csv_file = await client.get(f"/projects/{project.id}/visits.csv")
        new = await client.get("/projects/create/")

    assert f'href="/projects/{project.id}/visits/"' not in report.text
    assert (log.status_code, csv_file.status_code) == (404, 404)
    # New projects start in this mode.
    assert '<input type="checkbox" name="consent_exempt" checked' in new.text


async def test_settings_show_the_opt_out_switch(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "*.example.com")
    add_visit(db_session, project, "www.example.com", "/")
    add_visit(db_session, project, "shop.example.com", "/")
    site = db_session.scalars(
        select(Site).where(Site.hostname == "www.example.com")
    ).one()
    site.optout_path, site.optout_seen_at = "/privacy", site.created_at
    db_session.commit()

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        settings = f"/projects/{project.id}/settings/"
        page = await client.get(settings)
        tracking = await client.get(settings + "tracking/")
        privacy = await client.get(settings + "privacy/")

    assert 'aria-label="Opt-out switch">&lt;div data-aa-optout&gt;&lt;/div&gt;' in (
        tracking.text
    )
    assert (
        'Opt-out switch on <a href="https://www.example.com/privacy">/privacy</a>'
        in page.text
    )
    assert page.text.count("Opt-out switch not seen yet") == 1  # the shop
    # The consent exemption's check names the site without it.
    assert "Not seen on shop.example.com" in privacy.text


@pytest.mark.parametrize(
    ("retention_days", "respect_dnt", "kept", "conservees", "dnt"),
    [
        (395, True, "kept for 395 days, then deleted", "conservées 395 jours", True),
        (None, False, "kept until [publisher] deletes them", "jusqu", False),
    ],
)
async def test_the_privacy_notice_follows_the_settings(
    litestar_app, db_session, owner, owner_cookies,
    retention_days, respect_dnt, kept, conservees, dnt,
) -> None:  # fmt: skip
    project = make_project(db_session, owner, "*.example.com")
    project.retention_days, project.respect_dnt = retention_days, respect_dnt
    db_session.commit()

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        page = await client.get(f"/projects/{project.id}/settings/privacy/")

    english = page.text.split('"Privacy notice in English">')[1].split("</pre>")[0]
    french = page.text.split('"Privacy notice in French">')[1].split("</pre>")[0]
    assert kept in english
    assert conservees in french
    assert ("Global Privacy Control" in english) is dnt
    assert ("Global Privacy Control" in french) is dnt
    # Shown as HTML to copy, the switch included.
    assert "&lt;div data-aa-optout&gt;&lt;/div&gt;" in english


async def test_archive_only_ones_own_project(
    litestar_app, db_session, owner_cookies
) -> None:
    stranger = User.new("s@example.com", "s")
    db_session.add(stranger)
    db_session.commit()
    theirs = make_project(db_session, stranger, "example.org")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.post(f"/projects/{theirs.id}/archive/")

    assert response.status_code == 404
    db_session.refresh(theirs)
    assert theirs.is_active


async def test_the_entry_pages_tab(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "*.example.com")
    add_visit(db_session, project, "a.example.com", "/landing")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.get(f"/projects/{project.id}/?range=7d&pages=entry")

    assert 'aria-current="true">Entry pages<' in response.text
    assert '<div id="tab-pages" hidden>' in response.text
    assert ">/landing<" in response.text
    # Other links keep the tab.
    assert 'href="?range=24h&amp;pages=entry"' in response.text


async def test_add_a_filter(litestar_app, db_session, owner, owner_cookies) -> None:
    project = make_project(db_session, owner, "example.com")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        added = await client.get(
            f"/projects/{project.id}/?range=7d&country=FR&add=page&value=%2Fpricing",
            follow_redirects=False,
        )
        unknown = await client.get(
            f"/projects/{project.id}/?range=7d&add=password&value=x",
            follow_redirects=False,
        )

    assert added.headers["location"] == (
        f"/projects/{project.id}/?range=7d&country=FR&page=%2Fpricing"
    )
    assert unknown.headers["location"] == f"/projects/{project.id}/?range=7d"


HTML = {"Accept": "text/html,application/xhtml+xml"}


async def test_errors_are_pages_for_browsers(
    litestar_app, db_session, owner_cookies
) -> None:
    stranger = User.new("s@example.com", "s")
    db_session.add(stranger)
    db_session.commit()
    theirs = make_project(db_session, stranger, "example.org")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        missing = await client.get(f"/projects/{uuid4()}/", headers=HTML)
        # Another account's: not confirmed to exist.
        theirs_page = await client.get(f"/projects/{theirs.id}/", headers=HTML)
        forbidden = await client.get("/admin/users/", headers=HTML)
        for_the_api = await client.get(f"/projects/{uuid4()}/")

    assert missing.status_code == theirs_page.status_code == 404
    assert '<h1 class="abl-card__title">Not found</h1>' in missing.text
    assert forbidden.status_code == 403
    assert "Not allowed" in forbidden.text
    assert for_the_api.json()["status_code"] == 404


async def test_settings_list_the_sites_so_far(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "*.example.com")
    add_visit(db_session, project, "b.example.com", "/")
    add_visit(db_session, project, "a.example.com", "/")
    empty = make_project(db_session, owner, "new.example.org", name="New")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        settings = await client.get(f"/projects/{project.id}/settings/")
        refused = await client.post(
            f"/projects/{project.id}/settings/",
            data={"name": "", "patterns": "*.example.com"},
        )
        nothing = await client.get(f"/projects/{empty.id}/settings/")

    # By hostname, each with a button to archive it.
    assert re.search(
        r'aria-label="Archive a\.example\.com".*aria-label="Archive b\.example\.com"',
        settings.text,
        re.DOTALL,
    )
    assert "b.example.com" in refused.text  # the form again, sites included
    assert "None yet" in nothing.text


async def test_the_campaigns_tab(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "example.com")
    add_visit(
        db_session,
        project,
        "example.com",
        "/",
        query="utm_source=x&utm_campaign=launch",
    )

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        referrers = await client.get(f"/projects/{project.id}/?range=7d")
        campaigns = await client.get(
            f"/projects/{project.id}/?range=7d&sources=campaigns"
        )

    # Both panels are on the page: switching tabs needs no reload (app.js).
    assert '<div id="tab-campaigns" hidden>' in referrers.text
    assert "launch (x)" in referrers.text
    assert 'aria-current="true">Campaigns<' in campaigns.text
    assert '<div id="tab-referrers" hidden>' in campaigns.text


async def test_search(litestar_app, db_session, owner, owner_cookies) -> None:
    lab = make_project(db_session, owner, "*.lab.example.com", name="Lab")
    add_visit(db_session, lab, "econ.lab.example.com", "/")
    make_project(db_session, owner, "shop.example.org", name="Shop")
    stranger = User.new("s@example.com", "s")
    db_session.add(stranger)
    db_session.commit()
    make_project(db_session, stranger, "lab.example.net", name="Their lab")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        one = await client.get("/projects/search/?q=econ", follow_redirects=False)
        several = await client.get("/projects/search/?q=example")
        none = await client.get("/projects/search/?q=nowhere")
        theirs = await client.get("/projects/search/?q=their")

    assert one.headers["location"] == f"/projects/{lab.id}/"  # via its site
    assert ">Lab<" in several.text
    assert ">Shop<" in several.text
    assert "Nothing found" in none.text
    assert "Their lab" not in theirs.text


async def test_the_quick_finders_projects(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    lab = make_project(db_session, owner, "*.lab.example.com", name="Lab")
    add_visit(db_session, lab, "econ.lab.example.com", "/")
    old = make_project(db_session, owner, "old.example.org", name="Old")
    stranger = User.new("s@example.com", "s")
    db_session.add(stranger)
    db_session.commit()
    shared = make_project(db_session, stranger, "shared.example.net", name="Shared")
    make_project(db_session, stranger, "theirs.example.net", name="Theirs")
    give_role(db_session, owner, "viewer", project=shared)
    db_session.commit()

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        await client.post(f"/projects/{old.id}/archive/")
        found = (await client.get("/projects/finder.json")).json()

    by_name = {entry["label"]: entry for entry in found}
    assert sorted(by_name) == ["Lab", "Old", "Shared"]  # not "Theirs"
    assert by_name["Lab"]["href"] == f"/projects/{lab.id}/"
    assert by_name["Lab"]["hosts"] == ["*.lab.example.com", "econ.lab.example.com"]
    assert by_name["Old"]["archived"]
    assert not by_name["Shared"]["archived"]


async def test_a_table_in_full(litestar_app, db_session, owner, owner_cookies) -> None:
    project = make_project(db_session, owner, "*.example.com")
    for host, path in [("a", "/pricing"), ("b", "/pricing"), ("c", "/about")]:
        add_visit(db_session, project, f"{host}.example.com", path)
    add_visit(db_session, project, "d.example.com", "/pricing", ago=timedelta(days=10))
    pages = f"/projects/{project.id}/details/pages/"

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        report = await client.get(f"/projects/{project.id}/?range=7d")
        details = await client.get(f"{pages}?range=7d")
        searched = await client.get(f"{pages}?range=7d&q=PRIC")
        unknown = await client.get(f"/projects/{project.id}/details/nothing/")
        no_page = await client.get(f"{pages}?p=0")

    assert 'href="details/pages/?range=7d">All pages<' in report.text
    # A row goes back to the report, filtered by it.
    assert '<a href="../../?range=7d&amp;page=%2Fpricing">/pricing</a>' in details.text
    pricing = re.search(r"/pricing</a>.*?</tr>", details.text, re.DOTALL)
    assert pricing
    cells = re.findall(r'<td class="abl-end[^"]*">(.*?)</td>', pricing.group(0))
    # 2 page views of 3, 1 the week before: twice as many.
    assert cells[:3] == ["<strong>2</strong>", "66.7%", "1"]
    assert "100%" in cells[3]
    assert ">/pricing<" in searched.text
    assert ">/about<" not in searched.text
    assert unknown.status_code == 404
    assert no_page.status_code == 400


async def test_engagement(litestar_app, db_session, owner, owner_cookies) -> None:
    project = make_project(db_session, owner, "*.example.com")
    add_visit(db_session, project, "a.example.com", "/slow")
    add_visit(db_session, project, "b.example.com", "/quiet")
    db_session.execute(
        update(Event).where(Event.path == "/slow").values(lcp_ms=4500, scroll=60)
    )
    db_session.commit()

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        report = await client.get(f"/projects/{project.id}/")
        details = await client.get(f"/projects/{project.id}/details/engagement/")

    tab = report.text.split('id="engagement"')[1]
    for page in (tab, details.text):
        slow = re.search(r"/slow</a>.*?</tr>", page, re.DOTALL)
        quiet = re.search(r"/quiet</a>.*?</tr>", page, re.DOTALL)
        assert slow
        assert quiet
        assert '<span class="abl-badge abl-tone-danger">4.5 s</span>' in slow.group(0)
        assert ">60%<" in slow.group(0)
        assert "abl-badge" not in quiet.group(0)  # nothing measured: dashes


async def test_not_found(litestar_app, db_session, owner, owner_cookies) -> None:
    project = make_project(db_session, owner, "*.example.com")
    for host in "abcdefghijk":
        add_visit(db_session, project, f"{host}.example.com", "/old")
    add_visit(db_session, project, "z.example.com", "/fine")
    db_session.execute(update(Event).where(Event.path == "/old").values(not_found=True))
    db_session.commit()

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        report = await client.get(f"/projects/{project.id}/")
        attention = await client.get("/attention/")

    card = report.text.split('id="not-found"')[1].split("</table>")[0]
    assert 'page=%2Fold">/old</a>' in card
    assert "Direct, or unknown" in card
    assert "/fine" not in card
    assert '<a href="#not-found">See the addresses not found</a>' in report.text
    assert "/old not found" in attention.text
    assert f'href="/projects/{project.id}/#not-found">Look<' in attention.text


async def test_screens_languages_and_versions(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "example.com")
    add_visit(db_session, project, "example.com", "/")
    db_session.execute(
        update(Visit).values(
            browser="Firefox", browser_version="131", screen="phone", language="fr"
        )
    )
    db_session.commit()
    p = f"/projects/{project.id}"

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        report = await client.get(f"{p}/?browsers=versions")
        french = await client.get(f"{p}/?language=fr")
        languages = await client.get(f"{p}/details/languages/")
        versions = await client.get(f"{p}/details/browser-versions/")

    assert 'aria-current="true">Browser versions<' in report.text
    assert '<div id="tab-browsers-names" hidden>' in report.text
    assert 'language=fr">French</a>' in report.text
    assert 'screen=phone">Phone</a>' in report.text
    assert "Language is <strong>French</strong>" in french.text
    assert ">French</a>" in languages.text
    assert ">Firefox 131</a>" in versions.text


async def test_page_flow(litestar_app, db_session, owner, owner_cookies) -> None:
    project = make_project(db_session, owner, "*.example.com")
    add_visit(db_session, project, "a.example.com", "/pricing", referrer_host="ref.org")
    p = f"/projects/{project.id}"

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        report = await client.get(f"{p}/?page=%2Fpricing")
        details = await client.get(f"{p}/details/pages/")
        flow = await client.get(f"{p}/flow/?page=%2Fpricing")
        no_page = await client.get(f"{p}/flow/")

    assert 'href="flow/?range=30d&amp;page=%2Fpricing">' in report.text
    assert 'href="../../flow/?range=30d&amp;page=%2Fpricing">flow</a>' in details.text
    assert "1 view of <strong>/pricing</strong>" in flow.text
    assert "Arrived from</span> ref.org" in flow.text
    assert "End of the visit" in flow.text
    assert no_page.status_code == 404


async def test_exit_pages(litestar_app, db_session, owner, owner_cookies) -> None:
    project = make_project(db_session, owner, "example.com")
    add_visit(db_session, project, "example.com", "/thanks")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        report = await client.get(f"/projects/{project.id}/?range=7d&pages=exit")
        details = await client.get(f"/projects/{project.id}/details/exit-pages/")

    assert 'aria-current="true">Exit pages<' in report.text
    assert (
        'href="details/exit-pages/?range=7d&amp;pages=exit">All exit pages<'
        in report.text
    )
    assert details.status_code == 200
    assert ">/thanks</a>" in details.text


async def test_a_table_page_by_page(
    litestar_app, db_session, owner, owner_cookies, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stats, "BREAKDOWN_PAGE", 1)
    project = make_project(db_session, owner, "*.example.com")
    add_visit(db_session, project, "a.example.com", "/", country="FR")
    add_visit(db_session, project, "b.example.com", "/", country="FR")
    add_visit(db_session, project, "c.example.com", "/", country="DE")
    countries = f"/projects/{project.id}/details/countries/?range=7d"

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        first = await client.get(countries)
        second = await client.get(f"{countries}&p=2")

    assert "France" in first.text
    assert "Germany" not in first.text
    assert 'href="?range=7d&amp;p=2">Next' in first.text
    assert "Germany" in second.text
    assert 'href="?range=7d">' in second.text  # back to the first page
    assert "Next" not in second.text


async def test_campaigns_in_full(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    """Campaigns are named in Python: searched and paged there too."""
    project = make_project(db_session, owner, "*.example.com")
    for host, query in [
        ("a", "utm_source=x&utm_campaign=launch"),
        ("b", "utm_source=x&utm_campaign=launch"),
        ("c", "utm_source=newsletter"),
    ]:
        add_visit(db_session, project, f"{host}.example.com", "/", query=query)
    campaigns = f"/projects/{project.id}/details/campaigns/?range=7d"

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        everything = await client.get(campaigns)
        searched = await client.get(f"{campaigns}&q=NEWS")

    assert everything.text.index("launch (x)") < everything.text.index("newsletter")
    assert "66.7%" in everything.text
    assert "newsletter" in searched.text
    assert "launch (x)" not in searched.text


async def test_goals(litestar_app, db_session, owner, owner_cookies) -> None:
    project = make_project(db_session, owner, "example.com")
    add_visit(db_session, project, "example.com", "/docs/install")
    settings = f"/projects/{project.id}/settings/tracking/"

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        added = await client.post(
            f"/projects/{project.id}/goals/",
            data={"kind": "page", "value": "/docs/*"},
            follow_redirects=False,
        )
        refused = await client.post(
            f"/projects/{project.id}/goals/", data={"kind": "page", "value": "docs"}
        )
        page = await client.get(settings)
        report = await client.get(f"/projects/{project.id}/?range=7d")
        filtered = await client.get(f"/projects/{project.id}/?range=7d&page=/docs/*")
        [goal] = db_session.scalars(select(Goal)).all()
        await client.post(f"/projects/{project.id}/goals/{goal.id}/delete")
        db_session.expire_all()
        left = db_session.scalars(select(Goal)).all()

    assert added.headers["location"] == settings + "#goals"
    assert refused.status_code == 400
    assert "A page is a path" in refused.text
    assert "<code>/docs/*</code>" in page.text
    # The goal's row filters the report to the visits that reached it.
    assert '<a href="?range=7d&amp;page=%2Fdocs%2F%2A">/docs/*</a>' in report.text
    assert "100.0%" in report.text
    assert 'aria-label="Remove this filter"' in filtered.text
    assert ">/docs/install<" in filtered.text
    assert left == []


async def test_funnels(litestar_app, db_session, owner, owner_cookies) -> None:
    project = make_project(db_session, owner, "example.com")
    add_visit(db_session, project, "example.com", "/pricing")
    p = f"/projects/{project.id}"
    settings = f"{p}/settings/tracking/"

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        added = await client.post(
            f"{p}/funnels/",
            data={"name": "Sign-up", "steps": "/pricing\nSignup"},
            follow_redirects=False,
        )
        refused = await client.post(
            f"{p}/funnels/", data={"name": "Short", "steps": "/pricing"}
        )
        page = await client.get(settings)
        report = await client.get(f"{p}/")
        [funnel] = db_session.scalars(select(Funnel)).all()
        await client.post(f"{p}/funnels/{funnel.id}/delete")
        db_session.expire_all()
        left = db_session.scalars(select(Funnel)).all()

    assert added.headers["location"] == settings + "#funnels"
    assert refused.status_code == 400
    assert "A funnel has 2 to 6 steps" in refused.text
    assert 'value="Short"' in refused.text  # the form as given
    assert "<code>/pricing</code> → <code>Signup</code>" in page.text
    assert ">Sign-up</h2>" in report.text
    assert 'href="?range=30d&amp;page=%2Fpricing">/pricing</a>' in report.text
    assert left == []


async def test_strangers_and_viewers_cant_add_goals(
    litestar_app, db_session, owner, owner_cookies, client_user, client_cookies
) -> None:
    """A stranger finds no project there; a viewer may not change it."""
    stranger = add_user(db_session, User.new("s@example.com", "s"))
    theirs = make_project(db_session, stranger, "theirs.example.com")
    mine = make_project(db_session, owner, "mine.example.com")
    give_role(db_session, client_user, "viewer", organization_id=mine.organization_id)
    goal = {"kind": "event", "value": "x"}

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        by_a_stranger = await client.post(f"/projects/{theirs.id}/goals/", data=goal)
    async with AsyncTestClient(app=litestar_app, cookies=client_cookies) as client:
        by_a_viewer = await client.post(f"/projects/{mine.id}/goals/", data=goal)

    assert (by_a_stranger.status_code, by_a_viewer.status_code) == (404, 403)
    assert db_session.scalars(select(Goal)).all() == []


async def test_the_countries_map(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "*.example.com")
    add_visit(db_session, project, "a.example.com", "/", country="FR")
    add_visit(db_session, project, "b.example.com", "/", country="FR")
    add_visit(db_session, project, "c.example.com", "/", country="DE")
    add_visit(db_session, project, "d.example.com", "/")  # unknown
    empty = make_project(db_session, owner, "new.example.org", name="New")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        report = await client.get(f"/projects/{project.id}/?range=7d")
        nothing = await client.get(f"/projects/{empty.id}/?range=7d")

    # Each country with visits filters the report; the busiest is the darkest.
    assert '<a href="?range=7d&amp;country=FR" tabindex="-1">' in report.text
    assert "<title>France: 2 visits</title>" in report.text
    assert re.search(r'world\.svg\?v=\w+#FR" style="--shade: 1\.0"', report.text)
    assert "#DE" in report.text
    assert 'class="aa-map' not in nothing.text


async def test_a_projects_pages_reach_none_of_anothers_rows(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    """Each route finds the row by its id within the project in its path,
    which its permission check is about: another project's ids change
    nothing."""
    stranger = add_user(db_session, User.new("s@example.com", "s"))
    theirs = make_project(db_session, stranger, "theirs.example.com")
    mine = make_project(db_session, owner, "mine.example.com")
    rows = {
        "goals": Goal(project_id=theirs.id, kind=GoalKind.EVENT, value="x"),
        "funnels": Funnel(project_id=theirs.id, name="f", steps=[["page", "/"]]),
        "segments": Segment(project_id=theirs.id, name="s", filters={"country": "FR"}),
        "annotations": Annotation(project_id=theirs.id, at=utcnow(), text="n"),
        "share": ShareLink(project_id=theirs.id, token="t" * 20, label="l"),
        "sites": Site(
            project_id=theirs.id,
            hostname="theirs.example.com",
            liveness_url="https://theirs.example.com/",
        ),
    }
    db_session.add_all(rows.values())
    db_session.commit()
    attempts = [
        *(f"{kind}/{rows[kind].id}/delete" for kind in rows if kind != "sites"),
        f"share/{rows['share'].id}/embed",
        *(f"sites/{rows['sites'].id}/{action}/" for action in ("archive", "unwatch")),
        f"sites/{rows['sites'].id}/watch/",
    ]
    form = {"sites": "https://evil.example", "url": "https://theirs.example.com/x"}

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        for attempt in attempts:
            await client.post(f"/projects/{mine.id}/{attempt}", data=form)

    db_session.expire_all()
    for row in rows.values():
        assert db_session.get(type(row), row.id) is not None
    site = db_session.get_one(Site, rows["sites"].id)
    assert (site.archived_at, site.liveness_url) == (
        None,
        "https://theirs.example.com/",
    )
    assert db_session.get_one(ShareLink, rows["share"].id).embed_on == ""


async def test_import_a_csv_file(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    """Into this project alone: another's hostnames are skipped."""
    project = make_project(db_session, owner, "example.com")
    other = make_project(db_session, owner, "other.org", name="Other")
    hits = (
        b"time,hostname,path,count\n"
        b"2024-05-01,example.com,/,2\n"
        b"2024-05-01,other.org,/,1\n"
    )

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        done = await client.post(
            f"/projects/{project.id}/import/", files={"data": ("hits.csv", hits)}
        )
        refused = await client.post(
            f"/projects/{project.id}/import/", files={"data": ("x.csv", b"\xff\xfe")}
        )

    assert done.status_code == 200
    assert "Imported 2 visits" in done.text
    assert "Skipped those of other.org" in done.text
    assert refused.status_code == 400
    assert "Not a CSV file of page views" in refused.text
    db_session.expire_all()
    owners = {v.project_id for v in db_session.scalars(select(Visit))}
    assert owners == {project.id}
    assert other.id not in owners
