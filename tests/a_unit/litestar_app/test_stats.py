"""Periods and time buckets: the pure part of the reports."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.litestar_app.services.stats import (
    Period,
    campaign_name,
    regroup,
    resolve_range,
    time_buckets,
)

PARIS = ZoneInfo("Europe/Paris")
KOLKATA = ZoneInfo("Asia/Kolkata")  # UTC+5:30


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


class TestPeriod:
    def test_previous_has_the_same_length(self) -> None:
        period = Period(utc(2026, 6, 10), utc(2026, 6, 17))
        assert period.previous == Period(utc(2026, 6, 3), utc(2026, 6, 10))

    def test_last(self) -> None:
        now = utc(2026, 6, 17, 12)
        assert Period.last(timedelta(days=1), now) == Period(utc(2026, 6, 16, 12), now)

    def test_granularity(self) -> None:
        assert Period.last(timedelta(days=2), utc(2026, 6, 17)).is_hourly
        assert not Period.last(timedelta(days=3), utc(2026, 6, 17)).is_hourly


class TestRegroup:
    COUNTS = {utc(2026, 6, 15, 21): 1, utc(2026, 6, 15, 22): 2, utc(2026, 6, 16, 9): 4}

    def test_days_follow_the_viewer_timezone(self) -> None:
        # 22:00 UTC is midnight in Paris (UTC+2 in June): the next day.
        assert regroup(self.COUNTS, PARIS, hourly=False) == {
            date(2026, 6, 15): 1,
            date(2026, 6, 16): 6,
        }
        assert regroup(self.COUNTS, ZoneInfo("UTC"), hourly=False) == {
            date(2026, 6, 15): 3,
            date(2026, 6, 16): 4,
        }

    def test_days_in_a_half_hour_zone(self) -> None:
        """Kolkata is UTC+5:30: 18:30 UTC is midnight, the next day."""
        counts = {utc(2026, 11, 1, 18, 15): 1, utc(2026, 11, 1, 18, 30): 2}
        assert regroup(counts, KOLKATA, hourly=False) == {
            date(2026, 11, 1): 1,
            date(2026, 11, 2): 2,
        }

    def test_hours_keep_half_hour_offsets(self) -> None:
        result = regroup({utc(2026, 6, 15, 0): 5}, KOLKATA, hourly=True)
        assert result == {datetime(2026, 6, 15, 5, 30, tzinfo=KOLKATA): 5}


class TestTimeBuckets:
    def test_days_cover_the_period_in_local_time(self) -> None:
        period = Period(utc(2026, 6, 14, 23), utc(2026, 6, 17, 23))
        assert time_buckets(period, PARIS) == [
            date(2026, 6, 15),
            date(2026, 6, 16),
            date(2026, 6, 17),
            date(2026, 6, 18),
        ]

    def test_hours_match_regrouped_keys(self) -> None:
        period = Period(utc(2026, 6, 15, 0, 20), utc(2026, 6, 15, 3))
        buckets = time_buckets(period, KOLKATA)
        assert len(buckets) == 3
        regrouped = regroup({utc(2026, 6, 15, 1): 1}, KOLKATA, hourly=True)
        assert set(regrouped) <= set(buckets)

    def test_dst_change_has_no_gap(self) -> None:
        # Paris springs forward at 01:00 UTC on 2026-03-29.
        period = Period(utc(2026, 3, 29, 0), utc(2026, 3, 29, 3))
        hours = [b.astimezone(PARIS).hour for b in time_buckets(period, PARIS)]
        assert hours == [1, 3, 4]

    def test_the_hour_the_clocks_go_back_shows_twice(self) -> None:
        """Paris falls back at 01:00 UTC on 2026-10-25: two local 02:00s."""
        period = Period(utc(2026, 10, 25, 0), utc(2026, 10, 25, 2))
        counts = {utc(2026, 10, 25, 0): 3, utc(2026, 10, 25, 1): 5}

        buckets = time_buckets(period, PARIS)
        regrouped = regroup(counts, PARIS, hourly=True)

        assert [b.astimezone(PARIS).hour for b in buckets] == [2, 2]
        assert [regrouped[b] for b in buckets] == [3, 5]


NEW_YORK = ZoneInfo("America/New_York")


class TestResolveRange:
    NOW = utc(2026, 6, 15, 3, 0)  # 05:00 in Paris, 23:00 on the 14th in New York

    def test_rolling(self) -> None:
        choice = resolve_range("7d", PARIS, self.NOW)
        assert choice.period == Period(self.NOW - timedelta(days=7), self.NOW)
        assert choice.label == "Last 7 days"

    def test_today_starts_at_local_midnight(self) -> None:
        paris = resolve_range("today", PARIS, self.NOW).period
        new_york = resolve_range("today", NEW_YORK, self.NOW).period
        assert paris.start == utc(2026, 6, 14, 22)  # June 15, 00:00 in Paris
        assert new_york.start == utc(2026, 6, 14, 4)  # June 14, 00:00 in New York
        assert paris.end == new_york.end == self.NOW

    def test_yesterday(self) -> None:
        period = resolve_range("yesterday", PARIS, self.NOW).period
        assert period == Period(utc(2026, 6, 13, 22), utc(2026, 6, 14, 22))

    def test_this_month(self) -> None:
        period = resolve_range("month", NEW_YORK, self.NOW).period
        assert period.start == utc(2026, 6, 1, 4)

    def test_custom_days_are_inclusive(self) -> None:
        choice = resolve_range(
            "custom", PARIS, self.NOW, start="2026-06-01", end="2026-06-02"
        )
        assert choice.period == Period(utc(2026, 5, 31, 22), utc(2026, 6, 2, 22))
        assert choice.key == "custom"

    @pytest.mark.parametrize(
        ("key", "start", "end"),
        [
            ("nonsense", "", ""),
            ("custom", "", ""),
            ("custom", "2026-06-02", "2026-06-01"),
            ("custom", "06/01/2026", "2026-06-02"),
        ],
    )
    def test_invalid_falls_back_to_the_default(
        self, key: str, start: str, end: str
    ) -> None:
        choice = resolve_range(key, PARIS, self.NOW, start=start, end=end)
        assert choice.key == "30d"


@pytest.mark.parametrize(
    ("query", "name"),
    [
        ("utm_source=newsletter&utm_campaign=spring", "spring (newsletter)"),
        ("utm_campaign=spring", "spring"),
        ("utm_source=chatgpt.com", "chatgpt.com"),
        ("utm_medium=email", ""),
        ("page=2", ""),
        ("", ""),
        ("utm_campaign=caf%C3%A9+d%27%C3%A9t%C3%A9", "café d'été"),
    ],
)
def test_campaign_name(query: str, name: str) -> None:
    assert campaign_name(query) == name


class TestCustomRange:
    NOW = utc(2026, 6, 15, 3, 0)

    def test_two_years_at_most(self) -> None:
        within = resolve_range("custom", PARIS, self.NOW, "2024-07-01", "2026-06-15")
        beyond = resolve_range("custom", PARIS, self.NOW, "2023-01-01", "2026-06-15")
        assert within.key == "custom"
        assert beyond.key == "30d"  # the default

    @pytest.mark.parametrize(
        ("start", "end"),
        [
            ("0001-01-01", "0001-02-01"),  # before the calendar, in Paris
            ("2026-01-01", "9999-12-31"),  # no day after
            ("1500-01-01", "1500-02-01"),  # before anything was tracked
            ("2026-06-15", "2026-06-01"),  # the wrong way round
            ("2026-06-15", "not a date"),
        ],
    )
    def test_impossible_dates_fall_back(self, start: str, end: str) -> None:
        assert resolve_range("custom", PARIS, self.NOW, start, end).key == "30d"
