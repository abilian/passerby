"""Reading an Umami pg_dump: COPY blocks, timestamps, names."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from passerby.imports.base import DumpError
from passerby.imports.umami import (
    browser_name,
    os_name,
    parse_id,
    parse_timestamp,
    read_copy,
)

if TYPE_CHECKING:
    from pathlib import Path

DUMP = (
    "-- PostgreSQL database dump\n"
    'COPY "public"."website" ("website_id", "name", "domain") FROM stdin;\n'
    "w1\tSite\texample.com\n"
    "\\.\n"
    "COPY public.session (session_id, browser, country) FROM stdin;\n"
    "s1\tchrome\tFR\n"
    "s2\t\\N\ta\\tb\\\\c\n"
    "\\.\n"
)


@pytest.fixture
def dump(tmp_path: Path) -> Path:
    path = tmp_path / "dump.sql"
    path.write_text(DUMP)
    return path


def test_quoted_copy_header(dump: Path) -> None:
    assert list(read_copy(dump, "website")) == [
        {"website_id": "w1", "name": "Site", "domain": "example.com"}
    ]


def test_unquoted_copy_header_nulls_and_escapes(dump: Path) -> None:
    rows = list(read_copy(dump, "session"))
    assert rows[0] == {"session_id": "s1", "browser": "chrome", "country": "FR"}
    assert rows[1] == {"session_id": "s2", "browser": None, "country": "a\tb\\c"}


def test_missing_table(dump: Path) -> None:
    with pytest.raises(DumpError, match="website_event"):
        list(read_copy(dump, "website_event"))


def test_a_row_with_too_few_fields(tmp_path: Path) -> None:
    path = tmp_path / "dump.sql"
    path.write_text(DUMP.replace("w1\tSite\texample.com", "w1\tSite"))

    with pytest.raises(DumpError, match="2 fields, not 3"):
        list(read_copy(path, "website"))


@pytest.mark.parametrize("value", ["not-a-uuid", "", None])
def test_ids_are_uuids(value: str | None) -> None:
    with pytest.raises(DumpError, match="Not a visit id"):
        parse_id(value, "visit")


@pytest.mark.parametrize(
    ("value", "microseconds"),
    [
        ("2025-06-23 23:34:19.54+00", 540000),
        ("2025-06-23 23:34:19.123456+00", 123456),
        ("2025-06-23 23:34:19+00", 0),
    ],
)
def test_timestamps(value: str, microseconds: int) -> None:
    expected = datetime(2025, 6, 23, 23, 34, 19, microseconds, tzinfo=UTC)
    assert parse_timestamp(value) == expected


def test_timestamp_with_offset_minutes() -> None:
    parsed = parse_timestamp("2025-06-23 23:34:19+05:30")
    assert parsed.utcoffset() == timedelta(hours=5, minutes=30)


@pytest.mark.parametrize("value", ["yesterday", "2025-05-08 23:32:02"])
def test_not_a_timestamp(value: str) -> None:
    """Without an offset, a time can't be placed."""
    with pytest.raises(DumpError):
        parse_timestamp(value)


@pytest.mark.parametrize(
    ("umami", "ours"),
    [("edge-chromium", "Edge"), ("ios", "Mobile Safari"), ("lynx", "lynx"), (None, "")],
)
def test_browser_names(umami: str | None, ours: str) -> None:
    assert browser_name(umami) == ours


@pytest.mark.parametrize(
    ("umami", "ours"),
    [("Windows 10", "Windows"), ("Mac OS", "Mac OS X"), ("Android OS", "Android")],
)
def test_os_names(umami: str, ours: str) -> None:
    assert os_name(umami) == ours
