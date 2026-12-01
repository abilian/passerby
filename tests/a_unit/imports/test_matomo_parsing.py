"""Reading a Matomo mysqldump: CREATE TABLE and INSERT statements, names."""

from __future__ import annotations

import gzip
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from passerby.imports.base import DumpError
from passerby.imports.matomo import browser_name, page, parse_time, read_inserts

if TYPE_CHECKING:
    from pathlib import Path

DUMP = (
    "-- MariaDB dump 10.19\n"
    "CREATE TABLE `matomo_log_action` (\n"
    "  `idaction` int(10) unsigned NOT NULL AUTO_INCREMENT,\n"
    "  `name` varchar(4096) DEFAULT NULL,\n"
    "  `blob` binary(8) NOT NULL,\n"
    "  PRIMARY KEY (`idaction`)\n"
    ") ENGINE=InnoDB;\n"
    "INSERT INTO `matomo_log_action` VALUES "
    "(1,'it\\'s a \\\\ (path), with\\nlines',0xC823),(2,NULL,'');\n"
    "INSERT INTO `matomo_log_action` VALUES (3,'-1.5e3',0x);\n"
)


def test_read_inserts(tmp_path: Path) -> None:
    path = tmp_path / "dump.sql"
    path.write_text(DUMP)

    assert list(read_inserts(path, "matomo_log_action")) == [
        {"idaction": "1", "name": "it's a \\ (path), with\nlines", "blob": b"\xc8#"},
        {"idaction": "2", "name": None, "blob": ""},
        {"idaction": "3", "name": "-1.5e3", "blob": b""},
    ]


def test_a_gzipped_dump(tmp_path: Path) -> None:
    path = tmp_path / "dump.sql.gz"
    path.write_bytes(gzip.compress(DUMP.encode()))

    assert len(list(read_inserts(path, "matomo_log_action"))) == 3


def test_a_row_with_the_wrong_number_of_fields(tmp_path: Path) -> None:
    path = tmp_path / "dump.sql"
    path.write_text(DUMP.replace("(2,NULL,'')", "(2,NULL)"))

    with pytest.raises(DumpError, match="2 fields, not 3"):
        list(read_inserts(path, "matomo_log_action"))


def test_rows_without_their_columns(tmp_path: Path) -> None:
    path = tmp_path / "dump.sql"
    path.write_text(DUMP.split(") ENGINE=InnoDB;\n")[1])

    with pytest.raises(DumpError, match="before the columns"):
        list(read_inserts(path, "matomo_log_action"))


@pytest.mark.parametrize(
    "written",
    [
        "INSERT INTO `matomo_log_action` (`idaction`, `name`, `blob`) VALUES ",
        "INSERT IGNORE INTO `matomo_log_action` VALUES ",
        "REPLACE INTO `matomo_log_action` VALUES ",
    ],
)
def test_rows_written_otherwise_are_refused(tmp_path: Path, written: str) -> None:
    """Skipped, they would make an import of nothing."""
    path = tmp_path / "dump.sql"
    path.write_text(DUMP.replace("INSERT INTO `matomo_log_action` VALUES ", written))

    with pytest.raises(DumpError, match="can't read"):
        list(read_inserts(path, "matomo_log_action"))


def test_page() -> None:
    assert page("www.example.com:8080/a/b?utm_source=x&y=1") == (
        "example.com",
        "/a/b",
        "utm_source=x&y=1",
    )
    assert page("example.com") == ("example.com", "/", "")


@pytest.mark.parametrize(
    ("code", "name"),
    [("FF", "Firefox"), ("HC", "HeadlessChrome"), ("UNK", ""), ("ZZ", ""),
     ("LinkedIn", "LinkedIn"), ("aiohttp", "aiohttp")],
)  # fmt: skip
def test_browser_name(code: str, name: str) -> None:
    assert browser_name(code) == name


def test_parse_time() -> None:
    assert parse_time("2025-05-08 23:32:02") == datetime(
        2025, 5, 8, 23, 32, 2, tzinfo=UTC
    )
    with pytest.raises(DumpError, match="Not a time"):
        parse_time("yesterday")
