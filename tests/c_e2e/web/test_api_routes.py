"""E2E tests for Litestar REST API routes.

These tests exercise the full HTTP request/response cycle for the REST API.
"""

from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

import pytest
from litestar.testing import AsyncTestClient
from neozen.storage.sqlalchemy.models import ApiToken
from sqlalchemy import select

from passerby.accounts.models import User, user_with_email
from passerby.db import utcnow
from passerby.projects.models import HostPattern, Project
from passerby.reporting.models import Funnel, Goal, GoalKind
from passerby.tracking.models import Event, Visit
from tests.c_e2e.conftest import add_visit, api_token
from tests.organizations import organization_of


@pytest.mark.anyio
class TestApiAuthentication:
    """Test API authentication with Bearer tokens via HTTP."""

    async def test_api_requires_auth_header(self, litestar_app) -> None:
        """Verify API requires Authorization header."""
        async with AsyncTestClient(app=litestar_app) as client:
            response = await client.get("/api/v1/projects")

            assert response.status_code == 401
            assert "Authentication required" in response.json().get("detail", "")

    async def test_api_rejects_invalid_token(self, litestar_app) -> None:
        """Verify API rejects invalid Bearer token."""
        async with AsyncTestClient(app=litestar_app) as client:
            response = await client.get(
                "/api/v1/projects",
                headers={"Authorization": "Bearer invalid_token_here"},
            )

            assert response.status_code == 401
            assert "Invalid API token" in response.json().get("detail", "")

    async def test_api_rejects_non_bearer_auth(self, litestar_app) -> None:
        """Verify API rejects non-Bearer authentication."""
        async with AsyncTestClient(app=litestar_app) as client:
            response = await client.get(
                "/api/v1/projects",
                headers={"Authorization": "Basic dXNlcjpwYXNz"},
            )

            assert response.status_code == 401


@pytest.mark.anyio
class TestApiProjectEndpointsRequireAuth:
    @pytest.mark.parametrize("suffix", ["/stats", "/visits", "/events"])
    async def test_requires_auth(self, litestar_app, suffix: str) -> None:
        async with AsyncTestClient(app=litestar_app) as client:
            response = await client.get(f"/api/v1/projects/{uuid4()}{suffix}")

            assert response.status_code == 401


@pytest.mark.anyio
class TestApiMeEndpoint:
    """Test API /me endpoint via HTTP."""

    async def test_me_requires_auth(self, litestar_app) -> None:
        """Verify /me endpoint requires authentication."""
        async with AsyncTestClient(app=litestar_app) as client:
            response = await client.get("/api/v1/me")

            assert response.status_code == 401


@pytest.fixture
def api_user_token(db_session) -> str:
    """Create a user with an API token and return the plaintext token."""
    user = User.new("api@example.com", "apiuser")
    user.set_password("pw")
    db_session.add(user)
    db_session.commit()
    return api_token(db_session, user)


@pytest.mark.anyio
@pytest.mark.parametrize("why", ["deactivated", "expired"])
async def test_a_token_stops_working(litestar_app, db_session, api_user_token, why):
    """With the account deactivated, or past the days it was issued for."""
    bearer = {"Authorization": f"Bearer {api_user_token}"}
    async with AsyncTestClient(app=litestar_app) as client:
        before = await client.get("/api/v1/me", headers=bearer)
        user = db_session.scalars(user_with_email("api@example.com")).one()
        if why == "deactivated":
            user.is_active = False
        else:
            token = db_session.scalars(select(ApiToken)).one()
            token.expires_at = utcnow() - timedelta(seconds=1)
        db_session.commit()
        after = await client.get("/api/v1/me", headers=bearer)

    assert (before.status_code, after.status_code) == (200, 401)


@pytest.fixture
def api_project(db_session, api_user_token) -> Project:
    """Create a project owned by the API user."""
    user = db_session.scalars(user_with_email("api@example.com")).one()
    project = Project(
        name="API Site", organization_id=organization_of(db_session, user)
    )
    db_session.add(project)
    db_session.commit()
    db_session.refresh(project)
    return project


@pytest.mark.anyio
class TestApiPaginationLimits:
    """The list endpoints must not accept unbounded or negative page arguments."""

    async def test_limit_above_maximum_is_rejected(
        self, litestar_app, api_user_token, api_project
    ) -> None:
        """A huge limit must be refused rather than pulling the whole table."""
        async with AsyncTestClient(app=litestar_app) as client:
            response = await client.get(
                f"/api/v1/projects/{api_project.id}/visits?limit=999999",
                headers={"Authorization": f"Bearer {api_user_token}"},
            )

            assert response.status_code == 400

    async def test_negative_offset_is_rejected(
        self, litestar_app, api_user_token, api_project
    ) -> None:
        """A negative offset must be refused."""
        async with AsyncTestClient(app=litestar_app) as client:
            response = await client.get(
                f"/api/v1/projects/{api_project.id}/events?offset=-1",
                headers={"Authorization": f"Bearer {api_user_token}"},
            )

            assert response.status_code == 400

    async def test_stats_accepts_a_date_range(
        self, litestar_app, api_user_token, api_project
    ) -> None:
        """Regression: a date without offset produced a naive datetime and a 500."""
        async with AsyncTestClient(app=litestar_app) as client:
            response = await client.get(
                f"/api/v1/projects/{api_project.id}/stats?start=2026-06-01&end=2026-06-30",
                headers={"Authorization": f"Bearer {api_user_token}"},
            )

            assert response.status_code == 200
            body = response.json()
            assert body["project"]["id"] == str(api_project.id)
            assert body["start"].startswith("2026-06-01")
            assert "chart" in body["stats"]

    async def test_pagination_reports_total(
        self, litestar_app, api_user_token, api_project
    ) -> None:
        """Pagination metadata must carry a real total, not just the page size."""
        async with AsyncTestClient(app=litestar_app) as client:
            response = await client.get(
                f"/api/v1/projects/{api_project.id}/visits",
                headers={"Authorization": f"Bearer {api_user_token}"},
            )

            assert response.status_code == 200
            pagination = response.json()["pagination"]
            assert pagination["total"] == 0
            assert pagination["has_next"] is False


@pytest.fixture
def other_users_project(db_session, api_user_token) -> Project:
    """A project owned by somebody other than the authenticated API user."""
    stranger = User.new("stranger@example.com", "stranger")
    stranger.set_password("pw")
    db_session.add(stranger)
    db_session.commit()
    db_session.refresh(stranger)

    project = Project(
        name="Theirs", organization_id=organization_of(db_session, stranger)
    )
    db_session.add(project)
    db_session.commit()
    db_session.refresh(project)
    return project


@pytest.mark.anyio
class TestApiOwnershipEnforcement:
    """Ownership is resolved by the DI container; it must still be enforced."""

    @pytest.mark.parametrize("suffix", ["/stats", "/visits", "/events"])
    async def test_other_users_project_is_forbidden(
        self, litestar_app, api_user_token, other_users_project, suffix: str
    ) -> None:
        async with AsyncTestClient(app=litestar_app) as client:
            response = await client.get(
                f"/api/v1/projects/{other_users_project.id}{suffix}",
                headers={"Authorization": f"Bearer {api_user_token}"},
            )

            assert response.status_code == 404

    @pytest.mark.parametrize("suffix", ["/visits", "/events"])
    async def test_a_consent_exempt_project_lists_no_visits(
        self, litestar_app, db_session, api_user_token, api_project, suffix: str
    ) -> None:
        api_project.consent_exempt = True
        db_session.commit()

        async with AsyncTestClient(app=litestar_app) as client:
            response = await client.get(
                f"/api/v1/projects/{api_project.id}{suffix}",
                headers={"Authorization": f"Bearer {api_user_token}"},
            )

        assert response.status_code == 404
        assert "consent-exempt" in response.json()["detail"]

    @pytest.mark.parametrize("suffix", ["/stats", "/visits", "/events"])
    async def test_unknown_project_is_not_found(
        self, litestar_app, api_user_token, api_project, suffix: str
    ) -> None:
        async with AsyncTestClient(app=litestar_app) as client:
            response = await client.get(
                f"/api/v1/projects/{uuid4()}{suffix}",
                headers={"Authorization": f"Bearer {api_user_token}"},
            )

            assert response.status_code == 404


@pytest.mark.anyio
class TestApiWithData:
    async def test_list_projects_and_stats(
        self, litestar_app, api_user_token, api_project
    ) -> None:
        async with AsyncTestClient(app=litestar_app) as client:
            response = await client.get(
                "/api/v1/projects",
                headers={"Authorization": f"Bearer {api_user_token}"},
            )

        assert response.status_code == 200
        (summary,) = response.json()["projects"]
        assert summary["project"]["name"] == "API Site"
        assert summary["stats"]["visits"] == 0

    async def test_start_after_end_is_rejected(
        self, litestar_app, api_user_token, api_project
    ) -> None:
        async with AsyncTestClient(app=litestar_app) as client:
            response = await client.get(
                f"/api/v1/projects/{api_project.id}/stats?start=2026-06-30&end=2026-06-01",
                headers={"Authorization": f"Bearer {api_user_token}"},
            )

        assert response.status_code == 400


@pytest.mark.anyio
async def test_api_stats_accept_filters(
    litestar_app, api_user_token, api_project
) -> None:
    async with AsyncTestClient(app=litestar_app) as client:
        response = await client.get(
            f"/api/v1/projects/{api_project.id}/stats?country=FR&page=%2F",
            headers={"Authorization": f"Bearer {api_user_token}"},
        )

    assert response.status_code == 200
    assert response.json()["stats"]["visits"] == 0


@pytest.mark.anyio
async def test_a_missing_token_says_which_scheme(litestar_app) -> None:
    async with AsyncTestClient(app=litestar_app) as client:
        response = await client.get("/api/v1/projects")

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.anyio
async def test_the_scheme_in_any_case(litestar_app, api_user_token) -> None:
    async with AsyncTestClient(app=litestar_app) as client:
        response = await client.get(
            "/api/v1/me", headers={"Authorization": f"bearer {api_user_token}"}
        )

    assert response.status_code == 200


@pytest.mark.anyio
async def test_a_refused_parameter_is_named(
    litestar_app, api_user_token, api_project
) -> None:
    async with AsyncTestClient(app=litestar_app) as client:
        response = await client.get(
            f"/api/v1/projects/{api_project.id}/visits?limit=999999",
            headers={"Authorization": f"Bearer {api_user_token}"},
        )

    assert response.status_code == 400
    assert "limit" in str(response.json()["extra"])


@pytest.mark.anyio
async def test_at_most_fifty_years_a_call(
    litestar_app, api_user_token, api_project
) -> None:
    async with AsyncTestClient(app=litestar_app) as client:
        response = await client.get(
            f"/api/v1/projects/{api_project.id}/stats?start=1991-01-01&end=2042-01-01",
            headers={"Authorization": f"Bearer {api_user_token}"},
        )

    assert response.status_code == 400
    assert "50 years" in response.json()["detail"]


def api_get(client: AsyncTestClient, token: str, path: str):
    return client.get(f"/api/v1{path}", headers={"Authorization": f"Bearer {token}"})


@pytest.fixture
def visited_project(db_session, api_project) -> Project:
    """The API user's project, with three visits: two of /pricing."""
    db_session.add(HostPattern(project_id=api_project.id, pattern="*.example.com"))
    db_session.flush()
    for host, path in [("a", "/pricing"), ("b", "/pricing"), ("c", "/about")]:
        add_visit(db_session, api_project, f"{host}.example.com", path)
    db_session.commit()
    return api_project


@pytest.mark.anyio
async def test_stats_give_goals_and_funnels_by_their_definitions(
    litestar_app, db_session, api_user_token, visited_project
) -> None:
    """They are models in the report: the API once failed on them."""
    project_id = visited_project.id
    db_session.add(Goal(project_id=project_id, kind=GoalKind.PAGE, value="/pricing"))
    db_session.add(
        Funnel(
            project_id=project_id,
            name="Buy",
            steps=[["page", "/about"], ["event", "Signup"]],
        )
    )
    db_session.commit()

    async with AsyncTestClient(app=litestar_app) as client:
        response = await api_get(
            client, api_user_token, f"/projects/{project_id}/stats"
        )
        none = await api_get(
            client, api_user_token, f"/projects/{project_id}/stats?compare=none"
        )
        wrong = await api_get(
            client, api_user_token, f"/projects/{project_id}/stats?compare=never"
        )

    stats = response.json()["stats"]
    assert stats["goals"][0]["goal"] == {"kind": "page", "value": "/pricing"}
    assert stats["goals"][0]["visits"] == 2
    assert stats["funnels"] == [
        {
            "funnel": {
                "name": "Buy",
                "steps": [
                    {"kind": "page", "value": "/about"},
                    {"kind": "event", "value": "Signup"},
                ],
            },
            "visits": [1, 0],
        }
    ]
    assert none.json()["stats"]["compare"] is None
    assert wrong.status_code == 400


@pytest.mark.anyio
async def test_a_table_in_full(litestar_app, api_user_token, visited_project) -> None:
    base = f"/projects/{visited_project.id}/tables"

    async with AsyncTestClient(app=litestar_app) as client:
        pages = await api_get(client, api_user_token, f"{base}/pages")
        searched = await api_get(client, api_user_token, f"{base}/pages?q=PRIC")
        unknown = await api_get(client, api_user_token, f"{base}/nothing")

    assert pages.json() == {
        "rows": [
            {"value": "/pricing", "count": 2, "previous": 0},
            {"value": "/about", "count": 1, "previous": 0},
        ],
        "total": 3,
        "more": False,
    }
    assert [row["value"] for row in searched.json()["rows"]] == ["/pricing"]
    assert unknown.status_code == 404


@pytest.mark.anyio
async def test_a_page_flow(litestar_app, api_user_token, visited_project) -> None:
    base = f"/projects/{visited_project.id}/flow"

    async with AsyncTestClient(app=litestar_app) as client:
        flow = await api_get(client, api_user_token, f"{base}?page=%2Fpricing")
        no_page = await api_get(client, api_user_token, base)

    assert flow.json() == {
        "views": 2,
        "came_from": [{"kind": "entry", "value": "", "views": 2}],
        "went_to": [{"kind": "exit", "value": "", "views": 2}],
    }
    assert no_page.status_code == 400


@pytest.mark.anyio
async def test_a_token_that_writes(litestar_app, db_session, api_project) -> None:
    """A note and an import; a token that only reads may do neither, nor
    a token on another's project."""
    user = db_session.scalars(user_with_email("api@example.com")).one()
    reads = {"Authorization": f"Bearer {api_token(db_session, user)}"}
    api_project.host_patterns.append(HostPattern(pattern="example.com"))
    stranger = User.new("stranger@example.com", "stranger")
    db_session.add(stranger)
    db_session.commit()
    writes_elsewhere = {
        "Authorization": f"Bearer {api_token(db_session, stranger, writes=True)}"
    }
    notes = f"/api/v1/projects/{api_project.id}/notes"
    hits = f"/api/v1/projects/{api_project.id}/hits/import"
    csv = b"time,url,count\n2024-05-01,https://example.com/,3\n"

    async with AsyncTestClient(app=litestar_app) as client:
        refused = await client.post(notes, json={"text": "v2"}, headers=reads)
        writes = {"Authorization": f"Bearer {api_token(db_session, user, writes=True)}"}
        note = await client.post(
            notes, json={"text": "Release 2", "at": "2024-05-01T10:00"}, headers=writes
        )
        empty = await client.post(notes, json={"text": " "}, headers=writes)
        imported = await client.post(hits, content=csv, headers=writes)
        broken = await client.post(hits, content=b"nope\n", headers=writes)
        other = await client.post(notes, json={"text": "x"}, headers=writes_elsewhere)

    assert refused.status_code == 403
    assert "only reads" in refused.json()["detail"]
    assert note.status_code == 201
    assert note.json()["at"] == "2024-05-01T10:00:00+00:00"
    assert empty.status_code == 400
    assert imported.json() == {
        "visits": 3,
        "events": 3,
        "unclaimed": {},
        "recorded_before": {},
    }
    assert broken.status_code == 400
    assert other.status_code == 404


@pytest.mark.anyio
async def test_events_sent_by_a_server(litestar_app, db_session, api_project) -> None:
    """Counted as the tracker's: one visit by address and browser, robots
    told apart, Do Not Track kept; only on the project's own hostnames."""
    user = db_session.scalars(user_with_email("api@example.com")).one()
    api_project.host_patterns.append(HostPattern(pattern="example.com"))
    other = Project(
        name="Other",
        organization_id=api_project.organization_id,
        host_patterns=[HostPattern(pattern="other.example")],
    )
    db_session.add(other)
    db_session.commit()
    events = f"/api/v1/projects/{api_project.id}/events"
    visitor = {
        "ip": "203.0.113.7",
        "user_agent": "Mozilla/5.0 (X11; Linux x86_64) Firefox/133.0",
        "accept_language": "fr-FR,fr;q=0.9",
    }
    writes = {"Authorization": f"Bearer {api_token(db_session, user, writes=True)}"}
    reads = {"Authorization": f"Bearer {api_token(db_session, user)}"}

    async with AsyncTestClient(app=litestar_app) as client:

        async def send(headers=writes, **body):
            return await client.post(events, json=visitor | body, headers=headers)

        page = await send(url="https://www.example.com/pricing?utm_source=news")
        signup = await send(
            url="https://example.com/signup", name="Signup", props={"plan": "pro"}
        )
        robot = await send(
            url="https://example.com/", ip="198.51.100.1", accept_language=""
        )
        objected = await send(url="https://example.com/", dnt=True)
        theirs = await send(url="https://other.example/")
        no_ip = await send(url="https://example.com/", ip="nope")
        no_agent = await send(url="https://example.com/", user_agent=" ")
        read_only = await send(url="https://example.com/", headers=reads)

    assert page.status_code == 202
    assert [r.json()["outcome"] for r in (page, signup, robot, objected)] == [
        "recorded",
        "recorded",
        "recorded",
        "dnt",
    ]
    assert [r.status_code for r in (theirs, no_ip, no_agent, read_only)] == [
        400,
        400,
        400,
        403,
    ]
    db_session.expire_all()
    visits = db_session.scalars(
        select(Visit)
        .where(Visit.project_id == api_project.id)
        .order_by(Visit.started_at)
    ).all()
    assert len(visits) == 2  # the visitor's, and the robot's
    assert (visits[0].language, visits[0].is_bounce) == ("fr", False)
    assert visits[0].excluded_reason is None
    assert visits[1].excluded_reason is not None  # no Accept-Language: a robot
    pageview, custom = db_session.scalars(
        select(Event).where(Event.visit_id == visits[0].id).order_by(Event.occurred_at)
    ).all()
    assert (pageview.path, pageview.query) == ("/pricing", "utm_source=news")
    assert (custom.name, custom.properties) == ("Signup", {"plan": "pro"})
