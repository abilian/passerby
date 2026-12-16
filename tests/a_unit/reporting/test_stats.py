"""Periods and time buckets: the pure part of the reports."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from passerby.reporting.periods import (
    Period,
    chart_position,
    regroup,
    resolve_range,
    time_buckets,
)
from passerby.reporting.stats import UTC_ZONE, campaign_name, took_in_order

PARIS = ZoneInfo("Europe/Paris")
KOLKATA = ZoneInfo("Asia/Kolkata")  # UTC+5:30


def utc(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=UTC)


def local_hours(buckets: list[datetime | date], tz: ZoneInfo) -> list[int]:
    """The local hour of each bucket: hourly buckets are moments."""
    hours = []
    for bucket in buckets:
        assert isinstance(bucket, datetime)
        hours.append(bucket.astimezone(tz).hour)
    return hours


class TestPeriod:
    def test_previous_has_the_same_length(self) -> None:
        period = Period(utc(2026, 6, 10), utc(2026, 6, 17))
        assert period.previous == Period(utc(2026, 6, 3), utc(2026, 6, 10))

    def test_compared(self) -> None:
        week = Period(utc(2026, 6, 10), utc(2026, 6, 17))
        years = Period(utc(2023, 2, 1), utc(2026, 6, 17))  # charted by month
        leap = Period(utc(2022, 1, 1), utc(2024, 2, 29))

        assert week.compared("previous", UTC_ZONE) == week.previous
        assert week.compared("none", UTC_ZONE) is None
        # 52 weeks earlier: a Wednesday still.
        earlier = week.compared("year", UTC_ZONE)
        assert earlier == Period(utc(2025, 6, 11), utc(2025, 6, 18))
        assert earlier.start.weekday() == week.start.weekday()
        # By month: the same dates.
        assert years.compared("year", UTC_ZONE) == Period(
            utc(2022, 2, 1), utc(2025, 6, 17)
        )
        assert leap.compared("year", UTC_ZONE) == Period(
            utc(2021, 1, 1), utc(2023, 2, 28)
        )

    def test_earlier_keeps_midnight_across_a_change_of_time(self) -> None:
        # April 1 to 11, 2026, from midnight in Paris (summer time, UTC+2).
        april = Period(utc(2026, 3, 31, 22), utc(2026, 4, 10, 22))

        week_before = april.earlier(timedelta(weeks=1), PARIS)
        year_before = april.compared("year", PARIS)

        # From midnight still, in winter time (UTC+1) for March 25: a
        # Wednesday, as April 1.
        assert week_before == Period(utc(2026, 3, 24, 23), utc(2026, 4, 3, 22))
        assert week_before.start.astimezone(PARIS).weekday() == 2
        assert year_before is not None
        assert year_before.start.astimezone(PARIS).hour == 0
        assert len(time_buckets(week_before, PARIS)) == len(time_buckets(april, PARIS))

    def test_last(self) -> None:
        now = utc(2026, 6, 17, 12)
        assert Period.last(timedelta(days=1), now) == Period(utc(2026, 6, 16, 12), now)

    @pytest.mark.parametrize(
        ("days", "unit"), [(2, "hour"), (3, "day"), (732, "day"), (733, "month")]
    )
    def test_unit(self, days: int, unit: str) -> None:
        assert Period.last(timedelta(days=days), utc(2026, 6, 17)).unit == unit


class TestRegroup:
    COUNTS = {utc(2026, 6, 15, 21): 1, utc(2026, 6, 15, 22): 2, utc(2026, 6, 16, 9): 4}

    def test_days_follow_the_viewer_timezone(self) -> None:
        # 22:00 UTC is midnight in Paris (UTC+2 in June): the next day.
        assert regroup(self.COUNTS, PARIS, "day") == {
            date(2026, 6, 15): 1,
            date(2026, 6, 16): 6,
        }
        assert regroup(self.COUNTS, ZoneInfo("UTC"), "day") == {
            date(2026, 6, 15): 3,
            date(2026, 6, 16): 4,
        }

    def test_days_in_a_half_hour_zone(self) -> None:
        """Kolkata is UTC+5:30: 18:30 UTC is midnight, the next day."""
        counts = {utc(2026, 11, 1, 18, 15): 1, utc(2026, 11, 1, 18, 30): 2}
        assert regroup(counts, KOLKATA, "day") == {
            date(2026, 11, 1): 1,
            date(2026, 11, 2): 2,
        }

    def test_hours_keep_half_hour_offsets(self) -> None:
        result = regroup({utc(2026, 6, 15, 0): 5}, KOLKATA, "hour")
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

    def test_months_over_years(self) -> None:
        period = Period(utc(2023, 12, 31, 23), utc(2026, 6, 17))
        buckets = time_buckets(period, PARIS)
        assert (len(buckets), buckets[0], buckets[-1]) == (
            30, date(2024, 1, 1), date(2026, 6, 1),
        )  # fmt: skip
        counts = {utc(2023, 12, 31, 23): 2, utc(2024, 1, 31, 12): 3}
        assert regroup(counts, PARIS, "month") == {date(2024, 1, 1): 5}

    def test_hours_match_regrouped_keys(self) -> None:
        period = Period(utc(2026, 6, 15, 0, 20), utc(2026, 6, 15, 3))
        buckets = time_buckets(period, KOLKATA)
        assert len(buckets) == 3
        regrouped = regroup({utc(2026, 6, 15, 1): 1}, KOLKATA, "hour")
        assert set(regrouped) <= set(buckets)

    def test_dst_change_has_no_gap(self) -> None:
        # Paris springs forward at 01:00 UTC on 2026-03-29.
        period = Period(utc(2026, 3, 29, 0), utc(2026, 3, 29, 3))
        assert local_hours(time_buckets(period, PARIS), PARIS) == [1, 3, 4]

    def test_the_hour_the_clocks_go_back_shows_twice(self) -> None:
        """Paris falls back at 01:00 UTC on 2026-10-25: two local 02:00s."""
        period = Period(utc(2026, 10, 25, 0), utc(2026, 10, 25, 2))
        counts = {utc(2026, 10, 25, 0): 3, utc(2026, 10, 25, 1): 5}

        buckets = time_buckets(period, PARIS)
        regrouped = regroup(counts, PARIS, "hour")

        assert local_hours(buckets, PARIS) == [2, 2]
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

    @pytest.mark.parametrize(
        ("key", "start", "end"),
        [
            ("last-month", utc(2026, 4, 30, 22), utc(2026, 5, 31, 22)),
            ("year", utc(2025, 12, 31, 23), utc(2026, 6, 15, 3)),  # now
            ("last-year", utc(2024, 12, 31, 23), utc(2025, 12, 31, 23)),
        ],
    )
    def test_past_months_and_years(
        self, key: str, start: datetime, end: datetime
    ) -> None:
        assert resolve_range(key, PARIS, self.NOW).period == Period(start, end)

    def test_last_month_in_january(self) -> None:
        now = utc(2027, 1, 10, 12)
        period = resolve_range("last-month", PARIS, now).period
        assert period == Period(utc(2026, 11, 30, 23), utc(2026, 12, 31, 23))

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
            ("custom", "06/01/2026", "2026-06-02"),
        ],
    )
    def test_invalid_falls_back_to_the_default(
        self, key: str, start: str, end: str
    ) -> None:
        choice = resolve_range(key, PARIS, self.NOW, start=start, end=end)
        assert choice.key == "30d"
        assert choice.error == (
            "" if key == "nonsense" else "Give both dates, as YYYY-MM-DD."
        )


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

    def test_fifty_years_at_most(self) -> None:
        within = resolve_range("custom", PARIS, self.NOW, "2012-11-01", "2026-06-15")
        beyond = resolve_range("custom", PARIS, self.NOW, "1991-01-01", "2042-01-01")
        assert (within.key, within.error) == ("custom", "")
        assert (beyond.key, beyond.error) == (
            "30d",
            "A period covers at most 50 years.",
        )

    @pytest.mark.parametrize(
        ("start", "end", "error"),
        [
            (
                "0001-01-01",
                "0001-02-01",
                "Nothing before 1990.",
            ),  # before the calendar, in Paris
            ("1500-01-01", "1500-02-01", "Nothing before 1990."),
            (
                "9999-12-01",
                "9999-12-31",
                "That's too far in the future.",
            ),  # no day after
            ("2026-06-15", "2026-06-01", "The period ends before it starts."),
            ("2026-06-15", "not a date", "Give both dates, as YYYY-MM-DD."),
        ],
    )
    def test_impossible_dates_fall_back_and_say_why(
        self, start: str, end: str, error: str
    ) -> None:
        choice = resolve_range("custom", PARIS, self.NOW, start, end)
        assert (choice.key, choice.error) == ("30d", error)


class TestChartPosition:
    """Where a note falls on the chart: 0 at the first point, 1 at the last."""

    def test_on_a_daily_chart(self) -> None:
        # Three Paris days, from their midnights (23:00 UTC in winter).
        period = Period(utc(2026, 11, 9, 23), utc(2026, 11, 12, 23))
        buckets = time_buckets(period, PARIS)
        assert len(buckets) == 3
        assert chart_position(utc(2026, 11, 9, 23), buckets, PARIS) == 0
        # Noon on the second day, in Paris: half way into its bucket.
        assert chart_position(utc(2026, 11, 11, 11), buckets, PARIS) == pytest.approx(
            0.75
        )
        # The last day runs past the last point: at most 1.
        assert chart_position(utc(2026, 11, 12, 22), buckets, PARIS) == 1

    def test_on_an_hourly_chart(self) -> None:
        period = Period(utc(2026, 11, 10), utc(2026, 11, 10, 4))
        buckets = time_buckets(period, PARIS)
        assert chart_position(
            utc(2026, 11, 10, 1, 30), buckets, PARIS
        ) == pytest.approx(1.5 / 3)

    def test_on_a_monthly_chart(self) -> None:
        period = Period(utc(2023, 12, 31, 23), utc(2026, 11, 30, 23))
        buckets = time_buckets(period, PARIS)
        middle = chart_position(utc(2025, 6, 1), buckets, PARIS)
        assert 0 < middle < 1

    def test_on_a_single_point(self) -> None:
        assert chart_position(utc(2026, 11, 10, 3), [utc(2026, 11, 10)], PARIS) == 0


def test_steps_taken_in_order() -> None:
    def at(*minutes: int) -> list[datetime]:
        return [utc(2026, 6, 10, 12, minute) for minute in minutes]

    assert took_in_order([at(1), at(2), at(3)]) == 3
    assert took_in_order([at(5), at(2), at(9)]) == 1  # the second came first
    assert took_in_order([at(1, 5), at(2), at(9)]) == 3  # the first time counts
    assert took_in_order([at(1), at(1), at(2)]) == 1  # a moment is one step
    assert took_in_order([at(), at(2)]) == 0
