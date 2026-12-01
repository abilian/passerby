"""Import history from a Matomo 4 or 5 MySQL/MariaDB dump (mysqldump
--hex-blob, possibly gzipped); what every import does is in `base`.

The dump is read directly, without restoring it: only the CREATE TABLE and
INSERT statements of the `site`, `log_visit`, `log_link_visit_action` and
`log_action` tables are used, whatever their prefix (`matomo_`, `piwik_`).

- Each Matomo visit becomes a Visit, each page view an Event; downloads,
  outlinks, site searches and Matomo's events are left out.
- Matomo records a referrer per visit: it goes with the visit's first page.
- Matomo's own exclusions (its bot list, excluded IP addresses) already
  applied; ours judge the browser's name: headless Chrome, which Matomo
  counts, is left out.

A dump that isn't one (no `log_visit` table, a row with the wrong number of
fields, a time that isn't one, rows written otherwise than `INSERT INTO
`t` VALUES`) stops the import with DumpError.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from functools import cached_property
from typing import TYPE_CHECKING
from uuid import UUID, uuid5

from passerby.projects.models import host_of, normalize_hostname
from passerby.tracking.models import DeviceType, Source

from .base import DumpError, Hit, Importer, Visitor, open_dump

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

# A value in an INSERT: a string, NULL, a hex blob, a number; and the
# punctuation between them.
_VALUE = re.compile(
    r"'((?:[^'\\]|\\.)*)'|(NULL)|0x([0-9A-Fa-f]*)|([-+0-9.eE]+)|([(),;])"
)
_ESCAPE = re.compile(r"\\(.)")
_ESCAPES = {"0": "\0", "b": "\b", "n": "\n", "r": "\r", "t": "\t", "Z": "\x1a"}
_CREATE = re.compile(r"CREATE TABLE `(\w+)` \($")
_INSERT = re.compile(r"INSERT INTO `(\w+)` VALUES ")
# Any other way of writing rows: with the columns' names, IGNORE, REPLACE.
_OTHER_INSERT = re.compile(r"(?:INSERT|REPLACE)\b[^`]*`(\w+)`")

# The page URLs, among Matomo's actions (titles, downloads, searches…).
PAGE_URL = "1"
# Matomo's ids are numbers: ours are made from them, the same each time.
NAMESPACE = UUID("5f1d9c1e-7a0e-4d2b-9c41-6a1b3e0f8d27")

# Matomo's browser codes (device-detector) → the families our user-agent
# parser reports. Other codes are dropped; names Matomo had no code for
# (apps, HTTP libraries) are kept as they are.
BROWSERS = {
    "BR": "Brave",
    "CH": "Chrome",
    "CI": "Chrome Mobile iOS",
    "CM": "Chrome Mobile",
    "CR": "Chromium",
    "CV": "Chrome Mobile WebView",
    "DD": "DuckDuckGo Mobile",
    "F1": "Firefox iOS",
    "FF": "Firefox",
    "FM": "Firefox Mobile",
    "HC": "HeadlessChrome",
    "IE": "IE",
    "MF": "Mobile Safari",
    "MU": "MiuiBrowser",
    "OP": "Opera",
    "PS": "Edge",
    "SB": "Samsung Internet",
    "SF": "Safari",
    "UC": "UC Browser",
    "YA": "Yandex Browser",
}
SYSTEMS = {
    "AND": "Android",
    "COS": "Chrome OS",
    "DEB": "Debian",
    "FED": "Fedora",
    "IOS": "iOS",
    "IPA": "iOS",
    "LIN": "Linux",
    "MAC": "Mac OS X",
    "UBT": "Ubuntu",
    "WIN": "Windows",
}
DEVICES = {
    "0": DeviceType.DESKTOP,
    "1": DeviceType.PHONE,
    "2": DeviceType.TABLET,
    "3": DeviceType.PHONE,  # a feature phone
    "10": DeviceType.PHONE,  # a phablet
}

Value = str | bytes | None
Row = dict[str, Value]


def _unescape(match: re.Match[str]) -> str:
    return _ESCAPES.get(match.group(1), match.group(1))


def read_inserts(path: Path, table: str) -> Iterator[Row]:
    """The rows of one table, as dicts keyed by column: strings, None, or
    bytes for hex blobs (numbers are strings too)."""
    columns: list[str] = []
    with open_dump(path) as lines:
        for line in lines:
            if (create := _CREATE.match(line)) and create.group(1) == table:
                columns = []
                for column in lines:
                    if not column.startswith("  `"):
                        break
                    columns.append(column.split("`")[1])
            elif (insert := _INSERT.match(line)) and insert.group(1) == table:
                if not columns:
                    msg = f"Rows before the columns of {table}"
                    raise DumpError(msg)
                yield from _tuples(line, insert.end(), table, columns)
            elif (other := _OTHER_INSERT.match(line)) and other.group(1) == table:
                msg = (
                    f"Rows of {table} written as {line[:40]!r}…, which this "
                    "import can't read: dump with mysqldump --hex-blob, without "
                    "--complete-insert or --insert-ignore"
                )
                raise DumpError(msg)


def _tuples(line: str, start: int, table: str, columns: list[str]) -> Iterator[Row]:
    row: list[Value] = []
    for match in _VALUE.finditer(line, start):
        text, null, blob, number, mark = match.groups()
        if mark == "(":
            row = []
        elif mark == ")":
            if len(row) != len(columns):
                msg = f"A {table} row with {len(row)} fields, not {len(columns)}"
                raise DumpError(msg)
            yield dict(zip(columns, row, strict=True))
        elif text is not None:
            row.append(_ESCAPE.sub(_unescape, text))
        elif blob is not None:
            row.append(bytes.fromhex(blob))
        elif not mark:
            row.append(None if null else number)


def parse_time(value: Value) -> datetime:
    """A DATETIME as Matomo stores it: in UTC, e.g. `2025-05-08 23:32:02`."""
    try:
        return datetime.fromisoformat(str(value)).replace(tzinfo=UTC)
    except ValueError as e:
        msg = f"Not a time: {value!r}"
        raise DumpError(msg) from e


def browser_name(code: str) -> str:
    """Our name for a browser code; a name Matomo had no code for is kept,
    an unknown code (`UNK`, or one not in BROWSERS) dropped."""
    known = BROWSERS.get(code)
    if known is not None:
        return known
    return "" if code.isupper() and len(code) <= 3 else code


def page(name: str) -> tuple[str, str, str]:
    """A page URL as Matomo stores it, without its scheme nor `www.`
    (`example.com/a/b?c=d`): its hostname, path and query string."""
    host, _, rest = name.partition("/")
    path, _, query = ("/" + rest).partition("?")
    return normalize_hostname(host), path, query


class MatomoImporter(Importer):
    source = Source.MATOMO

    @cached_property
    def _prefix(self) -> str:
        with open_dump(self.path) as lines:
            for line in lines:
                create = _CREATE.match(line)
                if create and create.group(1).endswith("log_visit"):
                    return create.group(1).removesuffix("log_visit")
        msg = f"No Matomo log_visit table in {self.path}"
        raise DumpError(msg)

    def _rows(self, table: str) -> Iterator[Row]:
        return read_inserts(self.path, self._prefix + table)

    def websites(self) -> list[tuple[str, str]]:
        return [
            (str(row["name"] or ""), host_of(str(row["main_url"] or "")))
            for row in self._rows("site")
        ]

    @cached_property
    def _pages(self) -> dict[Value, tuple[str, str, str]]:
        return {
            row["idaction"]: page(str(row["name"] or ""))
            for row in self._rows("log_action")
            if row["type"] == PAGE_URL
        }

    @cached_property
    def _visits(self) -> dict[str, tuple[Visitor, str]]:
        """Each visit's visitor, and the referrer it arrived from."""
        visits: dict[str, tuple[Visitor, str]] = {}
        for row in self._rows("log_visit"):
            visitor = row["idvisitor"]
            if not isinstance(visitor, bytes):
                msg = "Binary columns as text: dump with mysqldump --hex-blob"
                raise DumpError(msg)
            country = str(row["location_country"] or "").upper()
            visits[str(row["idvisit"])] = (
                Visitor(
                    visitor.hex(),
                    browser_name(str(row["config_browser_name"] or "")),
                    SYSTEMS.get(str(row["config_os"]), ""),
                    DEVICES.get(str(row["config_device_type"]), DeviceType.OTHER),
                    "" if country == "XX" else country,  # XX: unknown
                ),
                str(row["referer_url"] or ""),
            )
        return visits

    def hits(self) -> Iterator[Hit]:
        entered: set[str] = set()  # the visits whose first page was read
        for row in self._rows("log_link_visit_action"):
            url = self._pages.get(row["idaction_url"])
            if url is None:
                continue  # not a page view
            idvisit = str(row["idvisit"])
            if idvisit not in self._visits:
                msg = f"An action of visit {idvisit}, which isn't in log_visit"
                raise DumpError(msg)
            visitor, referrer = self._visits[idvisit]
            if idvisit in entered:
                referrer = ""
            entered.add(idvisit)
            hostname, path, query = url
            yield Hit(
                visit_id=uuid5(NAMESPACE, f"visit {idvisit}"),
                event_id=uuid5(NAMESPACE, f"action {row['idlink_va']!s}"),
                visitor=visitor,
                hostname=hostname,
                at=parse_time(row["server_time"]),
                path=path,
                query=query,
                referrer=referrer,
            )
