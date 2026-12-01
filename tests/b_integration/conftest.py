"""Configuration and fixtures for integration tests.

Database tests run on SQLite by default. Set TEST_DATABASE_URL to a
PostgreSQL database (e.g. postgresql:///abilian_analytics_test) to run them
there instead; its tables are dropped and re-created around each test.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from passerby.accounts.models import User
from passerby.accounts.users import personal_organization
from passerby.config import Settings, get_settings
from passerby.db import load_models
from passerby.projects.models import Project, Site
from passerby.tracking.models import Event, EventType, Visit
from passerby.web.main import create_app
from tests.schema import create_tables, drop_tables

load_models()  # registers every table

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Generator
    from pathlib import Path

    from litestar import Litestar
    from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

    from passerby.filtering.models import ExcludedReason


def test_database_url() -> str:
    """The async URI of the database under test."""
    uri = os.environ.get("TEST_DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    return Settings(DATABASE_URL=uri, DEBUG=True).async_database_url


@pytest.fixture
async def db_session() -> AsyncGenerator[AsyncSession]:
    """A session on an empty database with the full schema."""
    engine = create_async_engine(test_database_url())
    async with engine.begin() as conn:
        await conn.run_sync(drop_tables)
        await conn.run_sync(create_tables)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        yield session
    async with engine.begin() as conn:
        await conn.run_sync(drop_tables)
    await engine.dispose()


@pytest.fixture
async def engine(tmp_path: Path) -> AsyncGenerator[AsyncEngine]:
    """The same database, for several connections at once: a file on SQLite,
    and not :memory:."""
    url = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{tmp_path}/t.sqlite3"
    url = Settings(DATABASE_URL=url, DEBUG=True).async_database_url
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(drop_tables)
        await conn.run_sync(create_tables)
    yield engine
    async with engine.begin() as conn:
        await conn.run_sync(drop_tables)
    await engine.dispose()


@pytest.fixture
def litestar_app(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Generator[Litestar]:
    """Create Litestar app for testing, on the test database, in debug mode
    (which accepts the placeholder secret key), whatever the environment."""
    monkeypatch.setenv("DATABASE_URL", test_database_url())
    monkeypatch.setenv("DEBUG", "true")
    # An empty directory, not the developer's databases in data/geoip.
    monkeypatch.setenv("GEOIP_DIR", str(tmp_path / "geoip"))
    get_settings.cache_clear()
    yield create_app()
    get_settings.cache_clear()


# The time the integration tests' data is set around.
NOW = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)


class World:
    """Builds projects, sites, visits and events in one session. The projects
    belong to one user's organization."""

    def __init__(self, db: AsyncSession, user: User, organization_id: str) -> None:
        self.db = db
        self.user = user
        self.organization_id = organization_id

    @classmethod
    async def of(cls, db: AsyncSession) -> World:
        """A world whose user and organization exist already."""
        user = User.new("u@example.com", "u")
        db.add(user)
        await db.flush()
        own = await personal_organization(db, user)
        return cls(db, user, own.id)

    async def project(self, name: str = "Lab", **fields: object) -> Project:
        """A project, with any of its settings (blocked_countries, …)."""
        project = Project(name=name, organization_id=self.organization_id, **fields)
        self.db.add(project)
        await self.db.flush()
        return project

    async def site(self, project: Project, hostname: str = "") -> Site:
        """A site of the project; by default, a hostname of its own."""
        site = Site(project_id=project.id, hostname=hostname or f"{project.id}.example")
        self.db.add(site)
        await self.db.flush()
        return site

    async def event(
        self, visit: Visit, name: str, at: datetime, **properties: str
    ) -> None:
        """A custom event in a visit."""
        site_id = await self.db.scalar(
            select(Event.site_id).where(Event.visit_id == visit.id).limit(1)
        )
        self.db.add(
            Event(
                visit_id=visit.id,
                project_id=visit.project_id,
                site_id=site_id,
                type=EventType.CUSTOM,
                name=name,
                properties=properties,
                occurred_at=at,
                last_seen_at=at,
                path="/pricing",
                excluded=visit.excluded_reason is not None,
            )
        )
        await self.db.flush()

    async def visit(
        self,
        site: Site,
        at: datetime = NOW - timedelta(days=1),
        *paths: str,
        duration: timedelta = timedelta(0),
        excluded: ExcludedReason | None = None,
        country: str = "FR",
        asn: int | None = None,
        asn_org: str = "",
        referrer_host: str = "ref.example.org",
        query: str = "",
    ) -> Visit:
        """A visit with one page view per path, a second apart; the first
        came from `referrer_host` ("" for none)."""
        visit = Visit(
            project_id=site.project_id,
            visitor_hash="h",
            started_at=at,
            last_seen_at=at + duration,
            country=country,
            asn=asn,
            asn_org=asn_org,
            browser="Firefox",
            os="Linux",
            device_type="DESKTOP",
            is_bounce=len(paths) <= 1,
            excluded_reason=excluded,
            entry_path=(paths or ("/",))[0],
            entry_query=query,
            exit_path=(paths or ("/",))[-1],
        )
        self.db.add(visit)
        await self.db.flush()
        for i, path in enumerate(paths or ("/",)):
            self.db.add(
                Event(
                    visit_id=visit.id,
                    project_id=site.project_id,
                    site_id=site.id,
                    occurred_at=at + timedelta(seconds=i),
                    last_seen_at=at + timedelta(seconds=i),
                    path=path,
                    query=query if i == 0 else "",
                    referrer=f"https://www.{referrer_host}/a"  # as browsers send it
                    if i == 0 and referrer_host
                    else "",
                    referrer_host=referrer_host if i == 0 else "",
                    load_time=100.0,
                    excluded=excluded is not None,
                )
            )
        await self.db.flush()
        return visit


@pytest.fixture
async def world(db_session: AsyncSession) -> World:
    return await World.of(db_session)
