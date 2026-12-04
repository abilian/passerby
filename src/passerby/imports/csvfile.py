"""Import history from a CSV file, for any tool that can export its page
views, or its daily figures; what every import does is in `base`.

One row per page view, or per page and day with a `count`. The header names
the columns, in any order; `time`, and `url` or `hostname`, are required:

- time: 2024-05-01T10:02:00Z, or a day, 2024-05-01 or 20240501 (as Google
  Analytics writes it), at noon UTC; no zone, UTC
- url: https://example.com/page?utm_source=x, or hostname and path
- referrer: the address the visitor came from
- visit: the rows of one visit share it; without, each row is a visit
- count: so many visits of one page view, all alike (daily figures)
- event: a custom event's name, the row then no page view
- country: ISO 3166 code; browser, os: as the tool names them

Plausible's export, a zip file, is read as it is: its imported_pages file
names `date`, `page` and `pageviews`, read as time, path and count.

A row that isn't one (no time, no hostname, a count that isn't a number)
stops the import with DumpError, giving its line.
"""

from __future__ import annotations

import csv
import gzip
import io
import zipfile
from contextlib import contextmanager
from datetime import UTC, datetime, time
from pathlib import Path, PurePath
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, UUID, uuid5

from passerby.projects.models import normalize_hostname
from passerby.tracking.models import DeviceType, EventType, Source

from .base import DumpError, Hit, Importer, Report, Visitor, open_dump

if TYPE_CHECKING:
    from collections.abc import Generator, Iterator
    from typing import TextIO

    from sqlalchemy.ext.asyncio import AsyncSession

    from passerby.projects.models import Project

# What the ids of a file's visits and events are made from, with its lines.
NAMESPACE = uuid5(NAMESPACE_URL, "passerby:csv")
# A day without a time: the middle of it, so that no timezone moves it.
NOON = time(12, tzinfo=UTC)
# The visits are held in memory while read: a count past this is a mistake.
MAX_COUNT = 1_000_000
GZIP_MAGIC = b"\x1f\x8b"
# Other tools' names for our columns, when the file doesn't use ours.
ALIASES = {"date": "time", "page": "path", "pageviews": "count"}
# In Plausible's export, the page views per page and day.
PLAUSIBLE_PAGES = "imported_pages"


@contextmanager
def open_csv(path: Path) -> Generator[TextIO]:
    """The file, gzipped or not; or, in a zip file (Plausible's export), its
    page views."""
    if not zipfile.is_zipfile(path):
        with open_dump(path) as f:
            yield f
        return
    with zipfile.ZipFile(path) as archive:
        names = [
            name
            for name in archive.namelist()
            if PurePath(name).name.startswith(PLAUSIBLE_PAGES)
        ]
        if len(names) != 1:
            msg = f"a zip file holds one {PLAUSIBLE_PAGES} file: Plausible's export"
            raise DumpError(msg)
        with io.TextIOWrapper(archive.open(names[0]), encoding="utf-8-sig") as f:
            yield f


def parse_time(value: str) -> datetime:
    if len(value) in {len("2024-05-01"), len("20240501")}:
        return datetime.combine(datetime.fromisoformat(value).date(), NOON)
    moment = datetime.fromisoformat(value)
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def hit_ids(line: int, visit: str, n: int) -> tuple[UUID, UUID]:
    """A row's n-th hit's visit and event ids, the same on every reading."""
    event = uuid5(NAMESPACE, f"{line}:{n}")
    return uuid5(NAMESPACE, f"visit:{visit}") if visit else event, event


def row_hits(line: int, row: dict[str, str]) -> Iterator[Hit]:
    url = urlsplit(row.get("url", "").strip())
    hostname = normalize_hostname(url.netloc or row.get("hostname", ""))
    path = url.path if url.netloc else row.get("path", "").strip()
    path, _, query = path.partition("?")
    if url.query:
        query = url.query
    when = row.get("time", "").strip()
    count = row.get("count", "").strip() or "1"
    if not hostname or not when or not count.isdigit() or int(count) > MAX_COUNT:
        msg = f"line {line}: a time, a url or hostname, and a count if any"
        raise DumpError(msg)
    try:
        at = parse_time(when)
    except ValueError as e:
        msg = f"line {line}: {e}"
        raise DumpError(msg) from e
    event = row.get("event", "").strip()
    visit = row.get("visit", "").strip()
    for n in range(int(count)):
        visit_id, event_id = hit_ids(line, visit, n)
        yield Hit(
            visit_id=visit_id,
            event_id=event_id,
            visitor=Visitor(
                visitor_hash=f"csv:{visit_id.hex}",
                browser=row.get("browser", "").strip(),
                os=row.get("os", "").strip(),
                device_type=DeviceType.OTHER,
                country=row.get("country", "").strip().upper()[:2],
            ),
            hostname=hostname,
            at=at,
            path=path or "/",
            query=query,
            referrer=row.get("referrer", "").strip(),
            type=EventType.CUSTOM if event else EventType.PAGEVIEW,
            name=event,
        )


class CsvImporter(Importer):
    source = Source.CSV

    def websites(self) -> list[tuple[str, str]]:
        """None: a CSV file names no website. Its page views go to the
        projects claiming their hostnames."""
        return []

    def hits(self) -> Iterator[Hit]:
        try:
            with open_csv(self.path) as f:
                rows = csv.DictReader(f)
                names = rows.fieldnames or []
                rows.fieldnames = [
                    ALIASES[n] if n in ALIASES and ALIASES[n] not in names else n
                    for n in names
                ]
                fields = set(rows.fieldnames)
                if "time" not in fields or not fields & {"url", "hostname"}:
                    msg = "the header names no time column, or no url nor hostname"
                    raise DumpError(msg)
                for row in rows:
                    yield from row_hits(rows.line_num, row)
        # Not text, a broken gzip or zip file: not a CSV file either.
        except (
            UnicodeDecodeError,
            gzip.BadGzipFile,
            zipfile.BadZipFile,
            EOFError,
            csv.Error,
        ) as e:
            raise DumpError(str(e)) from e


async def import_into(project: Project, db: AsyncSession, content: bytes) -> Report:
    """A CSV file's content, gzipped or not, imported into the project alone
    (an upload, a post to the API). DumpError if it isn't one."""
    suffix = ".csv.gz" if content.startswith(GZIP_MAGIC) else ".csv"
    with NamedTemporaryFile(suffix=suffix) as f:
        f.write(content)
        f.flush()
        importer = CsvImporter(db, Path(f.name), project.organization_id, project)
        return await importer.run()
