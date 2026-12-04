"""Configuration and fixtures for E2E tests.

E2E tests exercise the full HTTP request/response cycle.
They test the application as a black box through its HTTP interface.
"""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile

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
from dishka import provide
from neozen.core.api_tokens import hash_api_token
from neozen.core.api_tokens.service import HINT_LENGTH
from neozen.core.crypto import generate_token, generate_token_hash_pair
from neozen.core.session import subject_stamp
from neozen.core.utils import generate_id
from neozen.storage.sqlalchemy.models import ApiToken, Session as SessionRow
from pydantic import Field
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from passerby.accounts.models import User
from passerby.accounts.oidc import IdentityProvider
from passerby.accounts.roles import Role
from passerby.accounts.tokens import NAME, PREFIX, scopes
from passerby.alerts.send import WebhookClient, webhook_client
from passerby.config import Settings
from passerby.db import utcnow
from passerby.projects.icons import IconFetcher, icon_client
from passerby.projects.models import HostPattern, Project, Site
from passerby.tracking.models import Event, Visit
from passerby.web.di import CoreProvider, get_providers
from passerby.web.main import create_app
from tests.identity_provider import FakeProvider
from tests.organizations import organization_of
from tests.schema import create_tables, drop_tables

if TYPE_CHECKING:
    from litestar import Litestar

    from passerby.filtering.models import ExcludedReason

# This run's files, outside the checkout: another run, in parallel, has its
# own. (A killed run leaves them to the system's temporary directory.)
RUN_DIR = Path(tempfile.mkdtemp(prefix="passerby-e2e-"))


@atexit.register
def _remove_run_dir() -> None:
    shutil.rmtree(RUN_DIR, ignore_errors=True)


# SQLite file by default; set TEST_DATABASE_URL to a PostgreSQL database
# (e.g. postgresql:///abilian_analytics_test) to run against it instead.
TEST_DB_PATH = RUN_DIR / "test_e2e.db"
TEST_DB_URI = os.environ.get("TEST_DATABASE_URL", f"sqlite:///{TEST_DB_PATH}")
TEST_DB_URI_ASYNC = Settings(DATABASE_URL=TEST_DB_URI, DEBUG=True).async_database_url


class E2ETestSettings(Settings):
    """Settings for E2E tests."""

    model_config = {"env_file": None}

    database_url: str = Field(default=TEST_DB_URI_ASYNC, alias="DATABASE_URL")
    # An empty directory, not the developer's databases in data/geoip.
    geoip_dir: str = Field(default=str(RUN_DIR / "geoip"), alias="GEOIP_DIR")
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
    with engine.begin() as connection:
        drop_tables(connection)
        create_tables(connection)

    SessionLocal = sessionmaker(bind=engine)
    session = SessionLocal()

    try:
        yield session
        session.commit()
    finally:
        session.close()
        with engine.begin() as connection:
            drop_tables(connection)
        engine.dispose()
        if TEST_DB_URI.startswith("sqlite"):
            TEST_DB_PATH.unlink(missing_ok=True)


class TestCoreProvider(CoreProvider):
    """The production core provider, without the network."""

    def __init__(self, fake_provider: FakeProvider) -> None:
        super().__init__()
        self.fake_provider = fake_provider

    @provide
    async def identity_provider(
        self, settings: Settings
    ) -> AsyncIterator[IdentityProvider]:
        """The tests' identity provider, which only their settings name."""
        async with self.fake_provider.client() as client:
            yield IdentityProvider(settings, client)

    @provide
    async def icon_fetcher(self) -> AsyncIterator[IconFetcher]:
        """No network in tests: every site answers 404, so no project gets
        a favicon unless a test puts one there."""
        transport = httpx.MockTransport(lambda _request: httpx.Response(404))
        async with icon_client(transport) as client:
            yield IconFetcher(client, resolver=public_address)

    @provide
    async def webhooks(self) -> AsyncIterator[WebhookClient]:
        """No network in tests: every webhook takes the post, but those of
        REFUSING_HOOK."""
        transport = httpx.MockTransport(
            lambda request: httpx.Response(
                500 if request.url.host == REFUSING_HOOK else 200
            )
        )
        async with webhook_client(transport) as client:
            yield client


REFUSING_HOOK = "refuses.example.com"


async def public_address(hostname: str) -> list[str]:
    return ["93.184.215.14"]


def create_test_app(
    test_settings: E2ETestSettings, fake_provider: FakeProvider | None = None
) -> Litestar:
    """The production app, with the test settings and no network."""
    return create_app(
        test_settings,
        providers=[
            TestCoreProvider(fake_provider or FakeProvider()),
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


def signed_in(db_session: Session, user: User, settings: Settings) -> dict[str, str]:
    """The cookies of a new session for the user, as signing in makes it
    (passerby.accounts.sessions), written in the test's own database session."""
    token, token_hash = generate_token_hash_pair(
        settings.secret_key, prefix="nz_session_"
    )
    now = utcnow()
    db_session.add(
        SessionRow(
            token_hash=token_hash,
            subject_id=user.subject_id,
            created_at=now,
            expires_at=now + timedelta(seconds=settings.auth_session_timeout),
            last_activity_at=now,
            password_stamp=subject_stamp(user.subject),
        )
    )
    db_session.commit()
    return {settings.auth_cookie_name: token}


def api_token(db_session: Session, user: User, *, writes: bool = False) -> str:
    """A new API token of the user's, as the account page issues it
    (passerby.accounts.tokens), written in the test's own database session:
    its secret."""
    secret = generate_token(prefix=PREFIX)
    db_session.add(
        ApiToken(
            id=generate_id(),
            subject_id=user.subject_id,
            name=NAME,
            token_hash=hash_api_token(secret),
            hint=secret[: len(PREFIX) + HINT_LENGTH],
            scopes=" ".join(scopes(writes=writes)),
            expires_at=utcnow() + timedelta(days=365),
        )
    )
    db_session.commit()
    return secret


def add_user(db_session: Session, user: User) -> User:
    """An account, with its organization."""
    db_session.add(user)
    db_session.commit()
    organization_of(db_session, user)
    db_session.refresh(user)
    return user


@pytest.fixture
def owner(db_session: Session) -> User:
    """A user whose organization owns the projects made by `make_project`."""
    return add_user(
        db_session, User.new("owner@example.com", "owner", "owner-password")
    )


@pytest.fixture
def owner_cookies(
    db_session: Session, owner: User, test_settings: E2ETestSettings
) -> dict[str, str]:
    """Cookies of a logged-in session for `owner`."""
    return signed_in(db_session, owner, test_settings)


@pytest.fixture
def client_user(db_session) -> User:
    """Someone with an account who owns nothing: a client, a viewer."""
    return add_user(db_session, User.new("client@example.com", "client"))


@pytest.fixture
def client_cookies(db_session, client_user, test_settings) -> dict[str, str]:
    return signed_in(db_session, client_user, test_settings)


@pytest.fixture
def admin(db_session: Session) -> User:
    """An administrator (superuser)."""
    return add_user(
        db_session,
        User.new(
            "admin@example.com",
            "admin",
            "admin-password",
            roles=(Role.ADMINISTRATOR,),
        ),
    )


@pytest.fixture
def admin_cookies(
    db_session: Session, admin: User, test_settings: E2ETestSettings
) -> dict[str, str]:
    """Cookies of a logged-in session for `admin`."""
    return signed_in(db_session, admin, test_settings)


def make_project(
    db_session: Session, owner: User, *patterns: str, name: str = "Lab"
) -> Project:
    project = Project(
        name=name,
        organization_id=organization_of(db_session, owner),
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
