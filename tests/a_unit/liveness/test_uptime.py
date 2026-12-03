"""Uptime over a span, from the incidents alone."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from passerby.liveness.models import Incident
from passerby.liveness.status import uptime_pct

END = datetime(2026, 12, 3, tzinfo=UTC)
DAY = timedelta(days=1)


def incident(start: datetime, end: datetime | None) -> Incident:
    return Incident(started_at=start, ended_at=end, reason="")


def test_only_the_time_down_within_the_span_counts() -> None:
    incidents = [
        incident(END - 3 * DAY, END - 2 * DAY),  # before the span
        incident(END - DAY - DAY / 4, END - DAY + DAY / 4),  # half in it
        incident(END - DAY / 4, None),  # still open
    ]

    assert uptime_pct(incidents, END - DAY, END) == 50
    assert uptime_pct([], END - DAY, END) == 100
