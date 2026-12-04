"""Importing a CSV file into a real database."""

from __future__ import annotations

import zipfile
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from passerby.imports.base import DumpError
from passerby.imports.csvfile import CsvImporter
from passerby.projects.models import HostPattern, Project
from passerby.tracking.models import Event, EventType, Source, Visit

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.anyio

CSV = """\
time,url,referrer,visit,count,event
2024-05-01T10:00:00Z,https://lab.example.com/?utm_source=news&email=a,https://www.google.com/search?q=x,a,,
2024-05-01T10:02:00Z,https://lab.example.com/pricing,,a,,
2024-05-01T10:03:00Z,https://lab.example.com/pricing,,a,,signup
2024-05-02,https://lab.example.com/blog,,,3,
2024-05-02,https://other.example.org/,,,1,
"""


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "hits.csv"
    path.write_text(text)
    return path


@pytest.fixture
async def project(world) -> Project:
    return await world.project(
        "Lab", host_patterns=[HostPattern(pattern="lab.example.com")]
    )


async def test_page_views_and_daily_figures(
    world, db_session, project, tmp_path
) -> None:
    other = await world.project(
        "Other", host_patterns=[HostPattern(pattern="other.example.org")]
    )
    path = write(tmp_path, CSV)

    report = await CsvImporter(db_session, path, world.organization_id, project).run()
    again = await CsvImporter(db_session, path, world.organization_id, project).run()

    assert (report.visits, report.events) == (4, 6)
    assert report.unclaimed == {"other.example.org": 1}  # not the project's
    assert again.visits == 4
    visits = list(
        await db_session.scalars(
            select(Visit).where(Visit.source == Source.CSV).order_by(Visit.started_at)
        )
    )
    assert len(visits) == 4  # replaced, not added
    first = visits[0]
    assert (first.entry_path, first.entry_query, first.exit_path) == (
        "/",
        "utm_source=news",
        "/pricing",
    )
    assert not first.is_bounce
    assert visits[1].started_at == datetime(2024, 5, 2, 12, tzinfo=UTC)
    assert {v.project_id for v in visits} == {project.id}
    events = list(
        await db_session.scalars(select(Event).where(Event.source == Source.CSV))
    )
    assert [e.name for e in events if e.type is EventType.CUSTOM] == ["signup"]
    assert {e.referrer_host for e in events} == {"google.com", ""}
    assert not await db_session.scalar(
        select(Visit).where(Visit.project_id == other.id)
    )


async def test_a_file_that_isnt_one(world, db_session, project, tmp_path) -> None:
    for text in (
        "date,page\n2024-05-01,/\n",
        "time,hostname\n,lab.example.com\n",
        "time,hostname,count\n2024-05-01,lab.example.com,many\n",
        "time,hostname\nyesterday,lab.example.com\n",
    ):
        importer = CsvImporter(
            db_session, write(tmp_path, text), world.organization_id, project
        )
        with pytest.raises(DumpError):
            await importer.run()


async def test_a_file_saved_by_excel(world, db_session, project, tmp_path) -> None:
    """Excel's "CSV UTF-8" starts with a byte order mark."""
    path = write(tmp_path, "\ufeff" + CSV)

    report = await CsvImporter(db_session, path, world.organization_id, project).run()

    assert report.visits == 4


async def test_days_as_google_analytics_writes_them(
    world, db_session, project, tmp_path
) -> None:
    """20240501, from a GA4 report: at noon UTC, as 2024-05-01 is."""
    path = write(tmp_path, "time,hostname,path,count\n20240501,lab.example.com,/,2\n")

    await CsvImporter(db_session, path, world.organization_id, project).run()

    started = await db_session.scalars(select(Visit.started_at))
    assert set(started) == {datetime(2024, 5, 1, 12, tzinfo=UTC)}


PLAUSIBLE_PAGES = """\
"date","visitors","pageviews","exits","time_on_page","hostname","page"
"2024-05-01",2,3,1,40,"lab.example.com","/pricing"
"2024-05-02",1,0,0,0,"lab.example.com","/"
"""


async def test_plausibles_export(world, db_session, project, tmp_path) -> None:
    """The zip file as Plausible gives it: the page views per page and day
    are imported, the other files left."""
    path = tmp_path / "plausible_export.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("imported_visitors_20240501_20240502.csv", "date,visitors\n")
        archive.writestr("imported_pages_20240501_20240502.csv", PLAUSIBLE_PAGES)

    report = await CsvImporter(db_session, path, world.organization_id, project).run()

    assert (report.visits, report.events) == (3, 3)
    paths = await db_session.scalars(
        select(Event.path).where(Event.source == Source.CSV)
    )
    assert set(paths) == {"/pricing"}


async def test_a_zip_file_without_plausibles_pages(
    world, db_session, project, tmp_path
) -> None:
    path = tmp_path / "other.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("hits.csv", CSV)

    with pytest.raises(DumpError, match="Plausible's export"):
        await CsvImporter(db_session, path, world.organization_id, project).run()
