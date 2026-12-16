"""Files to download: the reports' tables and the visit log, as CSV."""

from __future__ import annotations

import csv
import io
import re
from collections.abc import AsyncIterable
from typing import TYPE_CHECKING, Any

from litestar.response import Stream

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterable, Sequence


def slugify(name: str) -> str:
    """A name fit for a file name: letters, digits and dashes."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "project"


# What makes a spreadsheet read a cell as a formula. Paths, referrers and
# campaign terms come from whoever sends hits: such a text is written with a
# quote first, so that it opens as the text it is.
FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


def csv_line(values: Sequence[Any]) -> str:
    """One CSV line; texts that a spreadsheet would run as formulas are
    defused (FORMULA_STARTS)."""
    out = io.StringIO()
    csv.writer(out).writerow(
        f"'{value}"
        if isinstance(value, str) and value.startswith(FORMULA_STARTS)
        else value
        for value in values
    )
    return out.getvalue()


def csv_number(value: float | None) -> float | int | str:
    """A measure as the CSV writes it: two decimals at most, a whole number
    without any, or empty."""
    if value is None:
        return ""
    rounded = round(value, 2)
    return int(rounded) if rounded.is_integer() else rounded


# Without a byte order mark, Excel reads a CSV file in the system's code
# page: accented letters come out garbled.
BOM = "\ufeff"


async def _marked(lines: AsyncIterable[str] | Iterable[str]) -> AsyncIterator[str]:
    yield BOM
    if isinstance(lines, AsyncIterable):
        async for line in lines:
            yield line
    else:
        for line in lines:
            yield line


def csv_download(lines: AsyncIterable[str] | Iterable[str], filename: str) -> Stream:
    """A CSV file, sent as it is written, under `filename`, that Excel
    opens in UTF-8."""
    return Stream(
        _marked(lines),
        media_type="text/csv; charset=utf-8",
        headers={"content-disposition": f'attachment; filename="{filename}"'},
    )
