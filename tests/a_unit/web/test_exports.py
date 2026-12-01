"""The CSV files' lines."""

from __future__ import annotations

import csv
import io

import pytest

from passerby.web.exports import csv_line


def cells(line: str) -> list[str]:
    return next(csv.reader(io.StringIO(line)))


@pytest.mark.parametrize(
    "text",
    ['=HYPERLINK("https://evil.example")', "+1+1", "-2+3", "@SUM(A1)", "\tx", "\rx"],
)
def test_a_text_a_spreadsheet_would_run_is_defused(text: str) -> None:
    assert cells(csv_line([text])) == ["'" + text]


def test_other_values_are_written_as_they_are() -> None:
    line = csv_line(["/pricing", "google.com", -3, 1.5, "", "a, b"])

    assert cells(line) == ["/pricing", "google.com", "-3", "1.5", "", "a, b"]
