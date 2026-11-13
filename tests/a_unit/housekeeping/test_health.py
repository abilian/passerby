"""The instance health checks, each on its own."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from app.housekeeping.health import (
    collection_check,
    geoip_check,
    retention_check,
    salt_check,
)

NOW = datetime(2026, 11, 12, 12, 0, tzinfo=UTC)


def test_geoip() -> None:
    missing = geoip_check("country", None, NOW)
    assert missing.tone == "danger"
    assert "geoip update" in missing.detail
    stale = geoip_check("asn", NOW - timedelta(days=60), NOW)
    assert stale.tone == "warning"
    assert "keep-updated" in stale.detail
    # Monthly releases: a database from the start of last month is fine.
    assert geoip_check("country", NOW - timedelta(days=40), NOW).tone == "success"


def test_salts() -> None:
    today = NOW.date()
    assert salt_check(None, today).tone == "success"
    assert salt_check(today - timedelta(days=1), today).tone == "success"
    old = salt_check(date(2026, 11, 2), today)
    assert old.tone == "danger"
    assert old.summary == "One is 10 days old"


def test_retention() -> None:
    assert retention_check(None, None, 30, NOW).tone == "success"
    assert retention_check(NOW - timedelta(days=31), None, 30, NOW).tone == "success"
    late = retention_check(NOW - timedelta(days=40), NOW - timedelta(days=50), 30, NOW)
    assert late.tone == "warning"
    assert "visits left out" in late.detail
    assert "unclaimed hostnames" in late.detail


def test_collection() -> None:
    assert collection_check(None, 0, NOW).tone == "neutral"  # nothing to collect
    assert collection_check(None, 3, NOW).tone == "warning"
    assert collection_check(NOW - timedelta(hours=2), 3, NOW).tone == "success"
    assert collection_check(NOW - timedelta(days=3), 3, NOW).tone == "warning"
