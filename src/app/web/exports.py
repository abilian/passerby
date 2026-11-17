"""Files to download: the reports' tables and the visit log, as CSV."""

from __future__ import annotations

import csv
import io
import re
from typing import TYPE_CHECKING, Any

from litestar.response import Stream

if TYPE_CHECKING:
    from collections.abc import AsyncIterable, Iterable, Sequence


def slugify(name: str) -> str:
    """A name fit for a file name: letters, digits and dashes."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "project"


def csv_line(values: Sequence[Any]) -> str:
    out = io.StringIO()
    csv.writer(out).writerow(values)
    return out.getvalue()


def csv_download(lines: AsyncIterable[str] | Iterable[str], filename: str) -> Stream:
    """A CSV file, sent as it is written, under `filename`."""
    return Stream(
        lines,
        media_type="text/csv; charset=utf-8",
        headers={"content-disposition": f'attachment; filename="{filename}"'},
    )
