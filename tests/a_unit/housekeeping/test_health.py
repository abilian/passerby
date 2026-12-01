"""The instance health checks, each on its own."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from passerby.housekeeping.health import (
    EXEMPT_RETENTION_DAYS,
    collection_check,
    exemption_checks,
    geoip_check,
    monitoring_check,
    retention_check,
    salt_check,
)
from passerby.projects.models import Project, Site

NOW = datetime(2026, 11, 12, 12, 0, tzinfo=UTC)


def test_geoip() -> None:
    missing = geoip_check("country", None, NOW)
    assert missing.tone == "danger"
    assert "geoip update" in missing.detail
    stale = geoip_check("asn", NOW - timedelta(days=60), NOW)
    assert stale.tone == "warning"
    assert "job geoip" in stale.detail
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


def test_monitoring() -> None:
    """The worker checks every 5 minutes: none yet, or none for a while,
    means it isn't running."""
    assert monitoring_check(0, None, NOW).tone == "neutral"
    assert monitoring_check(2, None, NOW).tone == "warning"
    assert monitoring_check(2, NOW - timedelta(minutes=5), NOW).tone == "success"
    stopped = monitoring_check(1, NOW - timedelta(hours=1), NOW)
    assert stopped.tone == "danger"
    assert "passerby serve" in stopped.detail


def test_exemption_checks() -> None:
    """Each condition the settings decide: met, or what is missing."""
    met = Project(
        name="Met", consent_exempt=True, respect_dnt=True,
        retention_days=EXEMPT_RETENTION_DAYS,
    )  # fmt: skip
    seen = Site(hostname="www.example.com", optout_seen_at=NOW, optout_path="/p")
    old = Site(hostname="old.example.com", archived_at=NOW)  # archived: not asked
    lacking = Project(
        name="Lacking", consent_exempt=False, respect_dnt=False, retention_days=None
    )
    unseen = Site(hostname="shop.example.com")

    assert [c.tone for c in exemption_checks(met, [seen, old])] == ["success"] * 4
    checks = exemption_checks(lacking, [seen, unseen])
    assert [c.tone for c in checks] == ["warning"] * 4
    assert checks[1].summary == "Not seen on shop.example.com"
    assert checks[2].summary == "Visits kept forever"
    assert exemption_checks(met, [])[1].tone == "neutral"  # no site yet
