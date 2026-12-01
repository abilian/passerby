"""Importing a Matomo dump into a real database."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import func, select, update

from passerby.filtering.models import ExcludedReason
from passerby.imports.base import DumpError
from passerby.imports.matomo import MatomoImporter
from passerby.projects.models import HostPattern, Project
from passerby.tracking.models import Event, Source, Visit

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.ext.asyncio import AsyncSession


pytestmark = pytest.mark.anyio

VISIT_COLUMNS = [
    "idvisit", "idvisitor", "config_browser_name", "config_os",
    "config_device_type", "location_country", "referer_url",
]  # fmt: skip


SITES = [
    ["1", "'Lab'", "'https://lab.example.com'"],
    ["2", "'News'", "'https://www.news.example.org'"],
    ["3", "'PyParis'", "''"],  # no main URL: no project
]
ACTIONS = [
    ["1", "'lab.example.com/?utm_source=news&pk_vid=1'", "0", "1", "2"],
    ["2", "'lab.example.com/b'", "0", "1", "2"],
    ["3", "'Lab \\'home\\''", "0", "4", "NULL"],  # a title
    ["4", "'lab.example.com/doc.pdf'", "0", "3", "2"],  # a download
    ["5", "'news.example.org/'", "0", "1", "3"],
    ["6", "'other.example.org/'", "0", "1", "2"],
]


def table(name: str, columns: list[str], rows: list[list[str]]) -> str:
    """A table as mysqldump writes it: its columns, then its rows."""
    lines = [f"CREATE TABLE `{name}` ("]
    lines += [f"  `{column}` varchar(255) DEFAULT NULL," for column in columns]
    lines += [f"  PRIMARY KEY (`{columns[0]}`)", ") ENGINE=InnoDB;"]
    values = ",".join("(" + ",".join(row) + ")" for row in rows)
    lines.append(f"INSERT INTO `{name}` VALUES {values};")
    return "\n".join(lines) + "\n"


def write_dump(path: Path, visits: list[list[str]], actions: list[list[str]]) -> Path:
    path.write_text(
        table("matomo_log_visit", VISIT_COLUMNS, visits)
        + table("matomo_site", ["idsite", "name", "main_url"], SITES)
        + table(
            "matomo_log_action",
            ["idaction", "name", "hash", "type", "url_prefix"],
            ACTIONS,
        )
        + table(
            "matomo_log_link_visit_action",
            ["idlink_va", "idvisit", "server_time", "idaction_url", "idaction_name"],
            actions,
        )
    )
    return path


@pytest.fixture
def dump(tmp_path: Path) -> Path:
    visits = [
        # Firefox on Linux, from France, arriving from a search engine.
        ["1", "0xC823D5DA866CFC1C", "'FF'", "'LIN'", "0", "'fr'",
         "'https://www.google.com/search?q=secret'"],
        # Headless Chrome, which Matomo counts.
        ["2", "0x5EFAA581F871BC8D", "'HC'", "'LIN'", "0", "'us'", "NULL"],
        # From a blocked country.
        ["3", "0xAAE3EC8E325A9450", "'CH'", "'WIN'", "0", "'cn'", "NULL"],
        # Only a download: no page view, so no visit.
        ["4", "0x9708F27FF58101A0", "'CH'", "'WIN'", "0", "'fr'", "NULL"],
        # After Umami started on the site.
        ["5", "0x25708463B417FAEC", "'CH'", "'WIN'", "0", "'fr'", "NULL"],
        # On a website no project claims yet: it gets a project.
        ["6", "0x25B5258D7BA46CA5", "'MF'", "'IOS'", "1", "'xx'", "NULL"],
        # On a hostname no project claims.
        ["7", "0xCDB1E838A9649C81", "'CH'", "'WIN'", "0", "'fr'", "NULL"],
    ]  # fmt: skip
    actions = [
        ["1", "1", "'2025-06-01 10:00:00'", "1", "3"],
        ["2", "1", "'2025-06-01 10:01:00'", "2", "NULL"],
        ["3", "2", "'2025-06-02 10:00:00'", "1", "NULL"],
        ["4", "3", "'2025-06-02 11:00:00'", "2", "NULL"],
        ["5", "4", "'2025-06-03 10:00:00'", "4", "NULL"],
        ["6", "5", "'2026-01-02 10:00:00'", "1", "NULL"],
        ["7", "6", "'2025-06-04 10:00:00'", "5", "NULL"],
        ["8", "7", "'2025-06-05 10:00:00'", "6", "NULL"],
    ]
    return write_dump(tmp_path / "matomo.sql", visits, actions)


@pytest.fixture
async def project(world) -> Project:
    project = await world.project(
        "Lab",
        blocked_countries="CN",
        host_patterns=[HostPattern(pattern="lab.example.com")],
    )
    # Umami has been counting the site since the start of 2026.
    site = await world.site(project, "lab.example.com")
    visit = await world.visit(site, datetime(2026, 1, 1, tzinfo=UTC))
    await world.db.execute(
        update(Event).where(Event.visit_id == visit.id).values(source=Source.UMAMI)
    )
    await world.db.execute(
        update(Visit).where(Visit.id == visit.id).values(source=Source.UMAMI)
    )
    return project


@pytest.fixture
def owner(world, project: Project) -> str:
    """The organization that gets the projects."""
    return world.organization_id


async def count(db: AsyncSession, model: type[Visit | Event]) -> int:
    stmt = select(func.count()).select_from(model).where(model.source == Source.MATOMO)
    return (await db.execute(stmt)).scalar_one()


async def test_import(db_session, project, owner, dump) -> None:
    report = await MatomoImporter(db_session, dump, owner).run()

    assert (report.visits, report.events) == (4, 5)
    assert report.created_projects == [("News", "news.example.org")]
    assert report.unclaimed == {"other.example.org": 1}
    assert report.after_cutoff == {"lab.example.com": 1}

    visits = {
        visit.visitor_hash: visit
        for visit in await db_session.scalars(
            select(Visit).where(Visit.source == Source.MATOMO)
        )
    }
    first = visits["c823d5da866cfc1c"]
    assert (first.browser, first.os, first.device_type, first.country) == (
        "Firefox", "Linux", "DESKTOP", "FR",
    )  # fmt: skip
    assert not first.is_bounce
    assert first.excluded_reason is None
    assert (first.last_seen_at - first.started_at).total_seconds() == 60
    assert visits["5efaa581f871bc8d"].excluded_reason is ExcludedReason.HEADLESS
    assert visits["aae3ec8e325a9450"].excluded_reason is ExcludedReason.COUNTRY
    news = visits["25b5258d7ba46ca5"]
    assert (news.browser, news.os, news.device_type, news.country) == (
        "Mobile Safari", "iOS", "PHONE", "",
    )  # fmt: skip

    events = list(
        await db_session.scalars(
            select(Event).where(Event.visit_id == first.id).order_by(Event.occurred_at)
        )
    )
    assert [(e.path, e.query, e.referrer, e.referrer_host) for e in events] == [
        ("/", "utm_source=news", "https://www.google.com/search", "google.com"),
        ("/b", "", "", ""),  # Matomo keeps one referrer per visit
    ]


async def test_dry_run_writes_nothing(db_session, project, owner, dump) -> None:
    report = await MatomoImporter(db_session, dump, owner).run(dry_run=True)

    assert (report.visits, report.events) == (4, 5)
    assert await count(db_session, Visit) == 0
    assert list(await db_session.scalars(select(Project.name))) == ["Lab"]


async def test_importing_again_replaces(db_session, project, owner, dump) -> None:
    await MatomoImporter(db_session, dump, owner).run()
    await MatomoImporter(db_session, dump, owner).run()

    assert await count(db_session, Visit) == 4
    assert await count(db_session, Event) == 5
    umami = select(func.count()).where(Visit.source == Source.UMAMI)
    assert await db_session.scalar(umami) == 1


async def test_binary_columns_must_be_hex(db_session, project, owner, tmp_path) -> None:
    visits = [["1", "'\\0\\0binary'", "'FF'", "'LIN'", "0", "'fr'", "NULL"]]
    actions = [["1", "1", "'2025-06-01 10:00:00'", "1", "NULL"]]
    dump = write_dump(tmp_path / "text.sql", visits, actions)

    with pytest.raises(DumpError, match="--hex-blob"):
        await MatomoImporter(db_session, dump, owner).run()
