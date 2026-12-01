"""Import history from an Umami v2/v3 PostgreSQL dump (plain SQL, pg_dump,
possibly gzipped); what every import does is in `base`.

The dump is read directly, without restoring it: only the COPY blocks of
the `website`, `session` and `website_event` tables are used. Each Umami
visit becomes a Visit, each page view or custom event an Event, with
Umami's ids (made unique per project).

A dump that isn't one (a row with the wrong number of fields, an id or a
timestamp that isn't, an event whose session is missing) stops the import
with DumpError.
"""

from __future__ import annotations

import re
from datetime import datetime
from functools import cached_property
from typing import TYPE_CHECKING
from uuid import UUID

from passerby.projects.models import normalize_hostname
from passerby.tracking.models import DeviceType, EventType, Source

from .base import DumpError, Hit, Importer, Visitor, open_dump

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

_COPY = re.compile(r'^COPY (?:"?public"?\.)?"?(\w+)"? \((.*)\) FROM stdin;$')
_ESCAPE = re.compile(r"\\(.)")
_ESCAPES = {"t": "\t", "n": "\n", "r": "\r", "b": "\b", "f": "\f", "v": "\v"}

# Umami's browser names → the families our user-agent parser reports.
BROWSERS = {
    "chrome": "Chrome",
    "chromium-webview": "Chrome Mobile WebView",
    "crios": "Chrome Mobile iOS",
    "edge": "Edge",
    "edge-chromium": "Edge",
    "edge-ios": "Edge Mobile",
    "facebook": "Facebook",
    "firefox": "Firefox",
    "fxios": "Firefox iOS",
    "ie": "IE",
    "instagram": "Instagram",
    "ios": "Mobile Safari",
    "ios-webview": "Mobile Safari UI/WKWebView",
    "miui": "MiuiBrowser",
    "opera": "Opera",
    "safari": "Safari",
    "samsung": "Samsung Internet",
    "silk": "Amazon Silk",
    "yandexbrowser": "Yandex Browser",
}
DEVICES = {
    "desktop": DeviceType.DESKTOP,
    "laptop": DeviceType.DESKTOP,
    "mobile": DeviceType.PHONE,
    "tablet": DeviceType.TABLET,
}


Row = dict[str, str | None]


def _unescape(value: str) -> str | None:
    """A COPY text field: \\N is NULL, backslash escapes are decoded."""
    if value == r"\N":
        return None
    return _ESCAPE.sub(lambda m: _ESCAPES.get(m.group(1), m.group(1)), value)


def read_copy(path: Path, table: str) -> Iterator[Row]:
    """The rows of one table's COPY block, as dicts keyed by column."""
    with open_dump(path) as lines:
        for line in lines:
            match = _COPY.match(line.rstrip("\n"))
            if match and match.group(1) == table:
                columns = [c.strip().strip('"') for c in match.group(2).split(",")]
                break
        else:
            msg = f"No data for table {table!r} in {path}"
            raise DumpError(msg)
        for line in lines:
            if line == "\\.\n":
                return
            values = line.rstrip("\n").split("\t")
            if len(values) != len(columns):
                msg = f"A {table} row with {len(values)} fields, not {len(columns)}"
                raise DumpError(msg)
            yield dict(zip(columns, map(_unescape, values), strict=True))


def parse_id(value: str | None, what: str) -> UUID:
    """One of Umami's ids, all UUIDs."""
    try:
        return UUID(value or "")
    except ValueError as e:
        msg = f"Not a {what} id: {value!r}"
        raise DumpError(msg) from e


def parse_timestamp(value: str) -> datetime:
    """A timestamp as PostgreSQL writes it, e.g. `2025-05-08 23:32:02.54+00`.
    Always with an offset: Umami's columns are `timestamptz`."""
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        parsed = None
    if parsed is None or parsed.tzinfo is None:
        msg = f"Not a timestamp: {value!r}"
        raise DumpError(msg)
    return parsed


def browser_name(value: str | None) -> str:
    return BROWSERS.get(value or "", value or "")


def os_name(value: str | None) -> str:
    if not value:
        return ""
    if value.startswith("Windows"):
        return "Windows"
    return {"Mac OS": "Mac OS X", "Android OS": "Android"}.get(value, value)


class UmamiImporter(Importer):
    source = Source.UMAMI

    @cached_property
    def _domains(self) -> dict[str | None, str]:
        return {row["website_id"]: row["domain"] or "" for row in self._websites}

    @cached_property
    def _websites(self) -> list[Row]:
        return list(read_copy(self.path, "website"))

    @cached_property
    def _sessions(self) -> dict[str | None, Visitor]:
        return {
            row["session_id"]: Visitor(
                row["session_id"] or "",
                browser_name(row["browser"]),
                os_name(row["os"]),
                DEVICES.get(row["device"] or "", DeviceType.OTHER),
                (row["country"] or "").strip(),
            )
            for row in read_copy(self.path, "session")
        }

    def websites(self) -> list[tuple[str, str]]:
        return [(row["name"] or "", row["domain"] or "") for row in self._websites]

    def hits(self) -> Iterator[Hit]:
        for row in read_copy(self.path, "website_event"):
            session_id = row["session_id"] or ""
            visitor = self._sessions.get(session_id)
            if visitor is None:  # the filtering rules would have nothing to judge
                msg = f"An event of session {session_id!r}, which isn't in session"
                raise DumpError(msg)
            domain = row["referrer_domain"] or ""
            referrer = f"https://{domain}{row['referrer_path'] or ''}" if domain else ""
            custom = row["event_type"] == "2"
            yield Hit(
                visit_id=parse_id(row["visit_id"], "visit"),
                event_id=parse_id(row["event_id"], "event"),
                visitor=visitor,
                hostname=normalize_hostname(
                    row["hostname"] or self._domains.get(row["website_id"], "")
                ),
                at=parse_timestamp(row["created_at"] or ""),
                path=row["url_path"] or "/",
                query=row["url_query"] or "",
                referrer=referrer,
                type=EventType.CUSTOM if custom else EventType.PAGEVIEW,
                name=(row["event_name"] or "") if custom else "",
            )
