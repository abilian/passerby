"""Importing an Umami dump into a real database."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from passerby.accounts.models import User
from passerby.accounts.users import personal_organization
from passerby.filtering.models import ExcludedReason
from passerby.imports.base import DumpError, in_project
from passerby.imports.umami import UmamiImporter
from passerby.projects.models import HostPattern, Project
from passerby.tracking.models import Event, Source, Visit

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.ext.asyncio import AsyncSession


pytestmark = pytest.mark.anyio

EVENT_COLUMNS = [
    "event_id", "website_id", "session_id", "created_at", "url_path", "url_query",
    "referrer_path", "referrer_query", "referrer_domain", "event_type",
    "event_name", "visit_id", "hostname",
]  # fmt: skip
WEBSITE, NEWS_WEBSITE = str(uuid4()), str(uuid4())
SESSION_FR, SESSION_CN = str(uuid4()), str(uuid4())
VISIT_A, VISIT_B, VISIT_C, VISIT_D, VISIT_E = (str(uuid4()) for _ in range(5))


def copy_block(table: str, columns: list[str], rows: list[list[str]]) -> str:
    header = ", ".join(f'"{c}"' for c in columns)
    lines = [f'COPY "public"."{table}" ({header}) FROM stdin;']
    lines += ["\t".join(row) for row in rows]
    return "\n".join([*lines, "\\.", ""])


def event(
    visit: str,
    session: str,
    at: str,
    path: str,
    hostname: str,
    referrer: str = "",
    website: str = WEBSITE,
    query: str = "\\N",
    referrer_query: str = "\\N",
) -> list[str]:
    return [
        str(uuid4()), website, session, at, path, query, "/" if referrer else "\\N",
        referrer_query, referrer or "\\N", "1", "\\N", visit, hostname,
    ]  # fmt: skip


@pytest.fixture
def dump(tmp_path: Path) -> Path:
    events = [
        # A two-page visit, arriving from a search engine, with a campaign
        # (kept) and other parameters (left out).
        event(VISIT_A, SESSION_FR, "2025-06-01 10:00:00.5+00", "/", "lab.example.com",
              "www.google.com", query="utm_source=news&email=a%40b.c",
              referrer_query="q=secret"),
        event(VISIT_A, SESSION_FR, "2025-06-01 10:01:00+00", "/b", "lab.example.com",
              "lab.example.com"),
        # A bounce from a blocked country.
        event(VISIT_B, SESSION_CN, "2025-06-02 10:00:00+00", "/", "lab.example.com"),
        # A hostname no project claims.
        event(VISIT_C, SESSION_FR, "2025-06-03 10:00:00+00", "/", "other.example.org"),
        # After native tracking started on this site.
        event(VISIT_D, SESSION_FR, "2026-01-01 10:00:00+00", "/", "lab.example.com"),
        # A website no project claims yet: it gets a project.
        event(VISIT_E, SESSION_FR, "2025-06-04 10:00:00+00", "/", "news.example.org",
              website=NEWS_WEBSITE),
    ]  # fmt: skip
    text = (
        copy_block(
            "website",
            ["website_id", "name", "domain"],
            [
                [WEBSITE, "Lab", "lab.example.com"],
                [NEWS_WEBSITE, "News", "news.example.org"],
            ],
        )
        + copy_block(
            "session",
            ["session_id", "browser", "os", "device", "country"],
            [
                [SESSION_FR, "chrome", "Windows 10", "laptop", "FR"],
                [SESSION_CN, "firefox", "Linux", "mobile", "CN"],
            ],
        )
        + copy_block("website_event", EVENT_COLUMNS, events)
    )
    path = tmp_path / "umami.sql"
    path.write_text(text)
    return path


@pytest.fixture
async def project(world) -> Project:
    project = await world.project(
        "Lab",
        blocked_countries="CN",
        host_patterns=[HostPattern(pattern="lab.example.com")],
    )
    # Our tracker has been running on the site since the start of 2026.
    site = await world.site(project, "lab.example.com")
    await world.visit(site, datetime(2026, 1, 1, tzinfo=UTC))
    return project


@pytest.fixture
def owner(world, project: Project) -> str:
    """The organization that gets the projects."""
    return world.organization_id


async def count(
    db: AsyncSession, model: type[Visit | Event], source: Source = Source.UMAMI
) -> int:
    stmt = select(func.count()).select_from(model).where(model.source == source)
    return (await db.execute(stmt)).scalar_one()


async def test_import(db_session, project, owner, dump) -> None:
    report = await UmamiImporter(db_session, dump, owner).run()

    assert (report.visits, report.events) == (3, 4)
    assert report.created_projects == [("News", "news.example.org")]
    news = (
        await db_session.scalars(select(Project).where(Project.name == "News"))
    ).one()
    assert news.organization_id == project.organization_id
    assert (
        await db_session.get_one(Visit, in_project(news, UUID(VISIT_E)))
    ).project_id == news.id
    assert report.unclaimed == {"other.example.org": 1}
    assert report.after_cutoff == {"lab.example.com": 1}

    a = await db_session.get_one(Visit, in_project(project, UUID(VISIT_A)))
    assert (a.browser, a.os, a.device_type, a.country) == (
        "Chrome", "Windows", "DESKTOP", "FR",
    )  # fmt: skip
    assert not a.is_bounce
    assert a.excluded_reason is None
    assert (a.entry_path, a.entry_query, a.exit_path) == ("/", "utm_source=news", "/b")
    assert (a.last_seen_at - a.started_at).total_seconds() == 59.5

    b = await db_session.get_one(Visit, in_project(project, UUID(VISIT_B)))
    assert b.is_bounce
    assert b.excluded_reason is ExcludedReason.COUNTRY
    b_events = await db_session.scalars(
        select(Event.excluded).where(Event.visit_id == b.id)
    )
    assert list(b_events) == [True]

    events = list(
        await db_session.scalars(
            select(Event)
            .where(Event.visit_id == in_project(project, UUID(VISIT_A)))
            .order_by(Event.occurred_at)
        )
    )
    assert [(e.path, e.query, e.referrer, e.referrer_host) for e in events] == [
        ("/", "utm_source=news", "https://www.google.com/", "google.com"),
        ("/b", "", "", ""),  # internal navigation
    ]


async def test_dry_run_writes_nothing(db_session, project, owner, dump) -> None:
    report = await UmamiImporter(db_session, dump, owner).run(dry_run=True)

    assert (report.visits, report.events) == (3, 4)
    assert report.created_projects == [("News", "news.example.org")]
    assert await count(db_session, Visit) == 0
    projects = list(await db_session.scalars(select(Project.name)))
    assert projects == ["Lab"]
    assert await count(db_session, Event) == 0


async def test_importing_again_replaces(db_session, project, owner, dump) -> None:
    await UmamiImporter(db_session, dump, owner).run()
    second = await UmamiImporter(db_session, dump, owner).run()

    assert second.created_projects == []  # the first import made it
    assert await count(db_session, Visit) == 3
    assert await count(db_session, Event) == 4
    assert await count(db_session, Visit, Source.NATIVE) == 1


async def test_another_organizations_import_leaves_this_one_alone(
    db_session, project, owner, dump, tmp_path
) -> None:
    """Importing again replaces what the tool brought to the projects filled,
    and nothing else: the client's next door keeps theirs, though Umami's
    ids happen to be the same."""
    await UmamiImporter(db_session, dump, owner).run()
    user = User.new("b@example.com", "b")
    db_session.add(user)
    await db_session.flush()
    theirs = await personal_organization(db_session, user)
    website = str(uuid4())
    path = tmp_path / "theirs.sql"
    path.write_text(
        copy_block("website", ["website_id", "name", "domain"],
                   [[website, "B", "b.example.net"]])
        + copy_block("session", ["session_id", "browser", "os", "device", "country"],
                     [[SESSION_FR, "chrome", "Windows 10", "laptop", "FR"]])
        + copy_block("website_event", EVENT_COLUMNS, [
            event(VISIT_A, SESSION_FR, "2025-06-01 10:00:00+00", "/", "b.example.net",
                  website=website),
        ])
    )  # fmt: skip

    await UmamiImporter(db_session, path, theirs.id).run()

    assert await count(db_session, Visit) == 4
    assert await count(db_session, Event) == 5


async def test_an_event_without_its_session_stops_the_import(
    db_session, project, owner, tmp_path
) -> None:
    path = tmp_path / "partial.sql"
    path.write_text(
        copy_block("website", ["website_id", "name", "domain"],
                   [[WEBSITE, "Lab", "lab.example.com"]])
        + copy_block("session", ["session_id", "browser", "os", "device", "country"],
                     [])
        + copy_block("website_event", EVENT_COLUMNS, [
            event(VISIT_A, SESSION_FR, "2025-06-01 10:00:00+00", "/", "lab.example.com"),
        ])
    )  # fmt: skip

    with pytest.raises(DumpError, match="isn't in session"):
        await UmamiImporter(db_session, path, owner).run()


async def test_a_visit_spanning_projects_counts_what_is_imported(
    db_session, project, owner, tmp_path
) -> None:
    """Its first part is kept; the report doesn't count the rest."""
    events = [
        event(VISIT_A, SESSION_FR, "2025-06-01 10:00:00+00", "/", "lab.example.com"),
        event(VISIT_A, SESSION_FR, "2025-06-01 10:01:00+00", "/", "news.example.org",
              website=NEWS_WEBSITE),
    ]  # fmt: skip
    path = tmp_path / "spanning.sql"
    path.write_text(
        copy_block(
            "website",
            ["website_id", "name", "domain"],
            [
                [WEBSITE, "Lab", "lab.example.com"],
                [NEWS_WEBSITE, "News", "news.example.org"],
            ],
        )
        + copy_block(
            "session",
            ["session_id", "browser", "os", "device", "country"],
            [[SESSION_FR, "chrome", "Windows 10", "laptop", "FR"]],
        )
        + copy_block("website_event", EVENT_COLUMNS, events)
    )

    report = await UmamiImporter(db_session, path, owner).run()

    assert (report.visits, report.events) == (1, 1)
    assert report.by_hostname == {"lab.example.com": 1}
    assert await count(db_session, Event) == 1
