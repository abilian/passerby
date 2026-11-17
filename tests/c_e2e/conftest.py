"""Configuration and fixtures for E2E tests.

E2E tests exercise the full HTTP request/response cycle.
They test the application as a black box through its HTTP interface.
"""

from __future__ import annotations

import os

# Import these at runtime for Dishka to resolve type hints
from collections.abc import (  # noqa: TC003 - Dishka needs this at runtime
    AsyncIterator,
    Generator,
)
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import pytest
from advanced_alchemy.base import UUIDAuditBase as Base
from dishka import provide
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.accounts.models import User
from app.config import Settings
from app.db import utcnow
from app.projects.icons import IconFetcher, icon_client
from app.projects.models import HostPattern, Project, Site
from app.tracking.models import Event, Visit

# Import models to ensure they're registered with Base
from app.web.auth.session import SessionManager
from app.web.di import CoreProvider, get_providers
from app.web.main import create_app

if TYPE_CHECKING:
    from litestar import Litestar

    from app.filtering.models import ExcludedReason

# SQLite file by default; set TEST_DATABASE_URL to a PostgreSQL database
# (e.g. postgresql:///abilian_analytics_test) to run against it instead.
TEST_DB_PATH = "test_e2e.db"
TEST_DB_URI = os.environ.get("TEST_DATABASE_URL", f"sqlite:///{TEST_DB_PATH}")
TEST_DB_URI_ASYNC = Settings(
    DATABASE_URL=TEST_DB_URI, DEBUG=True, _env_file=None
).async_database_url


class E2ETestSettings(Settings):
    """Settings for E2E tests."""

    model_config = {"env_file": None}

    database_url: str = TEST_DB_URI_ASYNC
    # Development mode: plain-HTTP cookies, which the test client keeps.
    debug: bool = True
    secret_key: str = "e2e-test-secret-key-for-testing-only"
    auth_cookie_name: str = "aa_session"


@pytest.fixture
def test_settings() -> E2ETestSettings:
    """Provide test settings for E2E tests."""
    return E2ETestSettings()


@pytest.fixture
def db_session() -> Generator[Session, None, None]:
    """Create database session for test setup (sync)."""
    engine = create_engine(TEST_DB_URI, echo=False)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)

    SessionLocal = sessionmaker(bind=engine)
    session = SessionLocal()

    try:
        yield session
        session.commit()
    finally:
        session.close()
        Base.metadata.drop_all(engine)
        engine.dispose()
        if TEST_DB_URI.startswith("sqlite"):
            Path(TEST_DB_PATH).unlink(missing_ok=True)


class TestCoreProvider(CoreProvider):
    """The production core provider, without the network."""

    @provide
    async def icon_fetcher(self) -> AsyncIterator[IconFetcher]:
        """No network in tests: every site answers 404, so no project gets
        a favicon unless a test puts one there."""
        transport = httpx.MockTransport(lambda _request: httpx.Response(404))
        async with icon_client(transport) as client:
            yield IconFetcher(client, resolver=public_address)


async def public_address(hostname: str) -> list[str]:
    return ["93.184.215.14"]


def create_test_app(test_settings: E2ETestSettings) -> Litestar:
    """The production app, with the test settings and no network."""
    return create_app(
        test_settings,
        providers=[
            TestCoreProvider(),
            *(p for p in get_providers() if not isinstance(p, CoreProvider)),
        ],
    )


@pytest.fixture
def litestar_app(db_session, test_settings) -> Litestar:
    """Create Litestar app for E2E testing.

    Note: db_session fixture ensures tables are created before app starts.
    """
    return create_test_app(test_settings)


# -----------------------------------------------------------------------------
# Users and projects
# -----------------------------------------------------------------------------


@pytest.fixture
def owner(db_session: Session) -> User:
    """A user who owns the projects made by `make_project`."""
    user = User(username="owner", email="owner@example.com")
    user.set_password("owner-password")
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


@pytest.fixture
def owner_cookies(owner: User, test_settings: E2ETestSettings) -> dict[str, str]:
    """Cookies of a logged-in session for `owner`."""
    cookie = SessionManager(test_settings).create_session(owner.id)
    return {test_settings.auth_cookie_name: cookie}


@pytest.fixture
def client_user(db_session) -> User:
    """Someone with an account who owns nothing: a client, a viewer."""
    user = User(username="client", email="client@example.com", password_hash="x")
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


@pytest.fixture
def client_cookies(client_user, test_settings) -> dict[str, str]:
    cookie = SessionManager(test_settings).create_session(client_user.id)
    return {test_settings.auth_cookie_name: cookie}


@pytest.fixture
def admin(db_session: Session) -> User:
    """An administrator (superuser)."""
    user = User(
        username="admin", email="admin@example.com", is_staff=True, is_superuser=True
    )
    user.set_password("admin-password")
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


@pytest.fixture
def admin_cookies(admin: User, test_settings: E2ETestSettings) -> dict[str, str]:
    """Cookies of a logged-in session for `admin`."""
    cookie = SessionManager(test_settings).create_session(admin.id)
    return {test_settings.auth_cookie_name: cookie}


def make_project(
    db_session: Session, owner: User, *patterns: str, name: str = "Lab"
) -> Project:
    project = Project(
        name=name,
        owner_id=owner.id,
        host_patterns=[HostPattern(pattern=p) for p in patterns],
    )
    db_session.add(project)
    db_session.commit()
    db_session.refresh(project)
    return project


def add_visit(
    db_session,
    project: Project,
    hostname: str,
    path: str,
    ago: timedelta = timedelta(hours=1),
    excluded: ExcludedReason | None = None,
    country: str = "",
    query: str = "",
    asn: int | None = None,
    asn_org: str = "",
    referrer_host: str = "",
) -> None:
    """A visit of one page view, on a new site of the project."""
    site = Site(project_id=project.id, hostname=hostname)
    db_session.add(site)
    db_session.flush()
    now = utcnow() - ago
    visit = Visit(
        project_id=project.id,
        visitor_hash="h",
        started_at=now,
        last_seen_at=now,
        excluded_reason=excluded,
        country=country,
        asn=asn,
        asn_org=asn_org,
        entry_path=path,
        entry_query=query,
        exit_path=path,
    )
    db_session.add(visit)
    db_session.flush()
    db_session.add(
        Event(
            visit_id=visit.id,
            project_id=project.id,
            site_id=site.id,
            occurred_at=now,
            last_seen_at=now,
            path=path,
            query=query,
            referrer_host=referrer_host,
            excluded=excluded is not None,
        )
    )
    db_session.commit()


def as_device(client, cookies: dict[str, str]) -> None:
    """Make a test client a browser holding these cookies (none: no session).

    Tests use one client each: every client runs the app in an event loop
    of its own, and a PostgreSQL connection pool belongs to the loop that
    opened it. Another device, or the API, is the same client with its
    cookies set again."""
    client.cookies.clear()
    client.cookies.update(cookies)
