"""Email reports: when one is due, what it covers, what it says."""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

from passerby.alerts.models import Frequency
from passerby.alerts.reports import change, covered, due_day, report_text
from passerby.projects.models import Project
from passerby.reporting.attention import Problem
from passerby.reporting.stats import Headline, Report

PARIS = ZoneInfo("Europe/Paris")


def local(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=PARIS)


def test_a_weekly_report_is_due_on_monday_from_seven() -> None:
    # Monday 16 November 2026.
    assert due_day(Frequency.WEEKLY, local(2026, 11, 16, 7, 0)) == date(2026, 11, 16)
    assert due_day(Frequency.WEEKLY, local(2026, 11, 16, 6, 59)) == date(2026, 11, 9)
    assert due_day(Frequency.WEEKLY, local(2026, 11, 19, 12)) == date(2026, 11, 16)


def test_a_monthly_report_is_due_on_the_first_from_seven() -> None:
    assert due_day(Frequency.MONTHLY, local(2026, 12, 1, 8)) == date(2026, 12, 1)
    assert due_day(Frequency.MONTHLY, local(2026, 12, 1, 6)) == date(2026, 11, 1)


def test_a_daily_report_is_due_every_morning_from_seven() -> None:
    assert due_day(Frequency.DAILY, local(2026, 11, 19, 7)) == date(2026, 11, 19)
    assert due_day(Frequency.DAILY, local(2026, 11, 19, 6)) == date(2026, 11, 18)


def test_what_a_report_covers() -> None:
    assert covered(Frequency.DAILY, date(2026, 11, 19)) == (
        date(2026, 11, 18),
        date(2026, 11, 18),
    )
    assert covered(Frequency.WEEKLY, date(2026, 11, 16)) == (
        date(2026, 11, 9),
        date(2026, 11, 15),
    )
    assert covered(Frequency.MONTHLY, date(2026, 12, 1)) == (
        date(2026, 11, 1),
        date(2026, 11, 30),
    )
    assert covered(Frequency.MONTHLY, date(2026, 1, 1)) == (
        date(2025, 12, 1),
        date(2025, 12, 31),
    )


def test_change() -> None:
    assert change(112, 100, "week") == "+12% on the week before"
    assert change(50, 100, "month") == "-50% on the month before"
    assert change(5, 0, "week") == "none the week before"
    assert change(0, 0, "week") == ""


def test_the_text() -> None:
    project = Project(name="Lab")
    report = Report(
        visits=1234,
        pageviews=2345,
        bounce_rate_pct=45.0,
        avg_visit_duration=80.0,
        compare=Headline(visits=1100, pageviews=2400),
        pages=[{"value": "/", "count": 320}, {"value": "/docs", "count": 12}],
    )
    problem = Problem("drop", "warning", "Traffic down 50%", "10 visits, against 20")

    subject, text = report_text(
        project,
        Frequency.WEEKLY,
        (date(2026, 11, 9), date(2026, 11, 15)),
        report,
        [problem],
        "https://stats/projects/1/",
    )

    assert subject == "Lab: your week, 9 Nov to 15 Nov 2026"
    assert "Visits             1,234   +12% on the week before" in text
    assert "Visit duration    1m 20s" in text
    assert "     320  /" in text
    assert "Top referrers" not in text  # none
    assert "- Traffic down 50%: 10 visits, against 20" in text
    assert (
        "https://stats/projects/1/?range=custom&start=2026-11-09&end=2026-11-15" in text
    )


def test_a_daily_report_names_its_day() -> None:
    report = Report(visits=3, pageviews=4, compare=Headline(visits=2, pageviews=4))
    day = date(2026, 11, 18)

    subject, text = report_text(
        Project(name="Lab"), Frequency.DAILY, (day, day), report, [], ""
    )

    assert subject == "Lab: your day, 18 Nov 2026"
    assert "+50% on the day before" in text
    assert "You get this report every day;" in text
