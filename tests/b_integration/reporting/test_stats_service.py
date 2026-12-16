"""The report figures against a real database (SQLite, or PostgreSQL)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

import pytest
from advanced_alchemy.filters import LimitOffset
from sqlalchemy import update

from passerby.filtering.models import ExcludedReason
from passerby.reporting.filters import AI_ASSISTANTS, Filters
from passerby.reporting.models import Funnel, Goal, GoalKind
from passerby.reporting.periods import Period, choose_range, time_buckets
from passerby.reporting.stats import (
    MIN_VISITS,
    AsyncStatsService,
    Engagement,
    Flow,
    NotFound,
    Step,
    Summary,
)
from passerby.tracking.models import DeviceType, Event, Visit
from passerby.web.repositories import NEWEST_VISITS_FIRST, AsyncVisitRepository
from tests.b_integration.conftest import NOW

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from passerby.projects.models import Project

pytestmark = pytest.mark.anyio

WEEK = Period(NOW - timedelta(days=7), NOW)


@pytest.fixture
def stats(db_session: AsyncSession) -> AsyncStatsService:
    return AsyncStatsService(db_session, NOW)


async def test_all_time_starts_with_the_first_visit(world, db_session) -> None:
    lab, other = await world.project("Lab"), await world.project("Other")
    await world.visit(await world.site(lab), datetime(2019, 3, 5, 23, 30, tzinfo=UTC))
    await world.visit(await world.site(other), datetime(2018, 1, 1, tzinfo=UTC))
    paris = ZoneInfo("Europe/Paris")

    choice = await choose_range(db_session, [lab], "all", paris, NOW)

    # March 6 had begun in Paris: its midnight, in UTC.
    assert choice.period == Period(datetime(2019, 3, 5, 23, tzinfo=UTC), NOW)
    assert choice.label == "All time"
    both = await choose_range(db_session, [lab, other], "all", paris, NOW)
    assert both.period.start.year == 2017  # Paris's January 1, in UTC


async def test_all_time_without_visits_is_today(world, db_session) -> None:
    project = await world.project()

    choice = await choose_range(db_session, [project], "all", ZoneInfo("UTC"), NOW)

    assert choice.period.start == NOW.replace(hour=0, minute=0, second=0, microsecond=0)


async def test_headline_figures(world, stats) -> None:
    project = await world.project()
    site = await world.site(project, "a.example.com")
    await world.visit(
        site, NOW - timedelta(days=1), "/", "/b", duration=timedelta(seconds=60)
    )
    await world.visit(site, NOW - timedelta(days=2), "/")

    result = await stats.get_stats(project, WEEK)

    assert (result.visits, result.pageviews) == (2, 3)
    assert result.bounce_rate_pct == 50
    assert type(result.bounce_rate_pct) is float  # the API sends it
    assert result.avg_visit_duration == pytest.approx(30)
    # A float on PostgreSQL too, whose EXTRACT is numeric: the API sends it.
    assert type(result.avg_visit_duration) is float
    assert result.avg_load_time == pytest.approx(100)
    assert result.pageviews_per_visit == 1.5


async def test_excluded_visits_are_left_out(world, stats) -> None:
    project = await world.project()
    site = await world.site(project, "a.example.com")
    await world.visit(site, NOW - timedelta(days=1), "/")
    await world.visit(
        site, NOW - timedelta(days=1), "/wp-login.php", excluded=ExcludedReason.BOT_UA
    )

    result = await stats.get_stats(project, WEEK)

    assert (result.visits, result.pageviews) == (1, 1)
    assert [row["value"] for row in result.pages] == ["/"]


async def test_last_seen_is_the_latest_counted_visit(world, stats) -> None:
    lab, quiet = await world.project("Lab"), await world.project("Quiet")
    site = await world.site(lab)
    await world.visit(site, NOW - timedelta(days=3))
    await world.visit(site, NOW - timedelta(days=2), duration=timedelta(minutes=5))
    await world.visit(site, NOW - timedelta(hours=1), excluded=ExcludedReason.BOT_UA)

    last = await stats._last_seen([lab.id, quiet.id])

    assert last == {lab.id: NOW - timedelta(days=2) + timedelta(minutes=5)}


async def test_the_period_is_respected(world, stats) -> None:
    project = await world.project()
    site = await world.site(project, "a.example.com")
    await world.visit(site, NOW - timedelta(days=1), "/inside")
    await world.visit(site, WEEK.start, "/first-instant")  # in: [start, end)
    await world.visit(site, WEEK.end, "/after")  # out
    await world.visit(site, NOW - timedelta(days=10), "/before")

    result = await stats.get_stats(project, WEEK)

    assert sorted(row["value"] for row in result.pages) == [
        "/first-instant",
        "/inside",
    ]
    assert result.compare is not None
    assert result.compare.visits == 1  # the previous week has /before
    assert result.compare.pageviews == 1


async def test_tables(world, stats) -> None:
    project = await world.project()
    a = await world.site(project, "a.example.com")
    b = await world.site(project, "b.example.com")
    await world.visit(a, NOW - timedelta(days=1), "/x", "/y")
    await world.visit(b, NOW - timedelta(days=1), "/x", country="DE")

    result = await stats.get_stats(project, WEEK)

    assert result.pages == [{"value": "/x", "count": 2}, {"value": "/y", "count": 1}]
    assert result.referrers == [{"value": "ref.example.org", "count": 2}]
    assert result.hostnames == [
        {"value": "a.example.com", "count": 2},
        {"value": "b.example.com", "count": 1},
    ]
    assert result.countries == [
        {"value": "DE", "count": 1},
        {"value": "FR", "count": 1},
    ]


async def test_site_filter(world, stats) -> None:
    project = await world.project()
    a = await world.site(project, "a.example.com")
    b = await world.site(project, "b.example.com")
    await world.visit(a, NOW - timedelta(days=1), "/a")
    await world.visit(b, NOW - timedelta(days=1), "/b")

    result = await stats.get_stats(project, WEEK, filters=Filters(site="b.example.com"))

    assert (result.visits, result.pageviews) == (1, 1)
    assert [row["value"] for row in result.pages] == ["/b"]


async def test_other_projects_are_left_out(world, stats) -> None:
    lab = await world.project("Lab")
    other = await world.project("Other")
    await world.visit(
        await world.site(lab, "lab.example.com"), NOW - timedelta(hours=1)
    )
    await world.visit(
        await world.site(other, "other.example.com"), NOW - timedelta(hours=1)
    )

    assert (await stats.get_stats(lab, WEEK)).visits == 1


async def test_daily_chart_in_the_viewer_timezone(world, stats) -> None:
    project = await world.project()
    site = await world.site(project, "a.example.com")
    # 22:30 UTC on June 13 is 00:30 on June 14 in Paris.
    await world.visit(site, datetime(2026, 6, 13, 22, 30, tzinfo=UTC))

    chart = (await stats.get_stats(project, WEEK, ZoneInfo("Europe/Paris"))).chart

    assert chart["granularity"] == "day"
    assert chart["labels"][0] == "2026-06-08"
    assert len(chart["labels"]) == 8
    by_day = dict(zip(chart["labels"], chart["visits"], strict=True))
    assert by_day[date(2026, 6, 14).isoformat()] == 1
    assert sum(chart["visits"]) == 1


async def test_daily_chart_in_a_half_hour_zone(world, stats) -> None:
    """Kolkata is UTC+5:30: the database's counts are fine enough for its
    midnights, at 18:30 UTC."""
    project = await world.project()
    site = await world.site(project, "a.example.com")
    await world.visit(site, datetime(2026, 6, 12, 18, 15, tzinfo=UTC))  # 23:45
    await world.visit(site, datetime(2026, 6, 12, 18, 45, tzinfo=UTC))  # 00:15

    chart = (await stats.get_stats(project, WEEK, ZoneInfo("Asia/Kolkata"))).chart

    by_day = dict(zip(chart["labels"], chart["visits"], strict=True))
    assert (by_day["2026-06-12"], by_day["2026-06-13"]) == (1, 1)


async def test_hourly_chart_for_short_periods(world, stats) -> None:
    project = await world.project()
    site = await world.site(project, "a.example.com")
    await world.visit(site, NOW - timedelta(minutes=90), "/", "/b")

    period = Period(NOW - timedelta(hours=24), NOW)
    chart = (await stats.get_stats(project, period)).chart

    assert chart["granularity"] == "hour"
    assert len(chart["labels"]) == 24
    assert chart["pageviews"][-2] == 2  # 10:30 falls in the 10:00 bucket


async def test_currently_online(world, stats) -> None:
    project = await world.project()
    site = await world.site(project, "a.example.com")
    await world.visit(site, NOW - timedelta(minutes=1))
    await world.visit(site, NOW - timedelta(hours=1))
    await world.visit(site, NOW, excluded=ExcludedReason.DATACENTER)

    result = await stats.get_stats(project, Period.last(timedelta(days=1), NOW))

    assert result.currently_online == 1


async def test_summaries_cover_every_project(world, stats) -> None:
    lab = await world.project("Lab")
    empty = await world.project("Empty")
    site = await world.site(lab, "lab.example.com")
    await world.visit(site, NOW - timedelta(days=1), "/", "/b")
    await world.visit(site, NOW - timedelta(days=1), "/")

    summaries = await stats.get_summaries([lab, empty], WEEK)

    assert summaries[lab.id] == Summary(
        visits=2,
        pageviews=3,
        pageviews_per_visit=1.5,
        bounce_rate_pct=50,
        avg_visit_duration=0,
    )
    assert summaries[empty.id] == Summary()


async def test_overview_compares_periods_and_draws_them(world, stats) -> None:
    lab = await world.project("Lab")
    empty = await world.project("Empty")
    site = await world.site(lab, "lab.example.com")
    await world.visit(site, NOW - timedelta(minutes=1), "/")  # online
    await world.visit(site, NOW - timedelta(days=2), "/", "/b")
    await world.visit(site, NOW - timedelta(days=9), "/")  # the week before
    await world.visit(site, NOW - timedelta(days=1), excluded=ExcludedReason.HEADLESS)
    await world.visit(site, NOW - timedelta(days=8), excluded=ExcludedReason.BOT_UA)
    await world.visit(site, NOW - timedelta(days=8), excluded=ExcludedReason.BOT_UA)

    week = Period.last(timedelta(days=7), NOW)
    overview = await stats.get_overview([lab, empty], week, ZoneInfo("UTC"))

    figures = overview[lab.id]
    assert (figures.visits, figures.pageviews) == (2, 3)
    assert figures.previous.visits == 1
    assert (figures.excluded, figures.prev_excluded) == (1, 2)
    assert figures.online == 1
    # Per day of the period, the eight it touches: today and two days ago;
    # nine days ago, in the period before. Excluded visits don't count.
    spark, before = figures.spark, figures.spark_previous
    assert len(spark) == len(before) == len(time_buckets(week, ZoneInfo("UTC"))) == 8
    assert (spark[-1], spark[-3], sum(spark)) == (1, 1, 2)
    assert (before[-3], sum(before)) == (1, 1)
    assert overview[empty.id].spark == (0,) * 8
    assert overview[empty.id].online == 0


async def test_overview_names_the_main_network_left_out(world, stats) -> None:
    lab = await world.project("Lab")
    site = await world.site(lab, "lab.example.com")
    bot = ExcludedReason.DATACENTER
    for asn, org, count in ((14061, "DigitalOcean", 2), (16509, "Amazon", 1)):
        for _ in range(count):
            await world.visit(site, excluded=bot, asn=asn, asn_org=org)
    # Before the period, and counted: neither weighs.
    for _ in range(3):
        await world.visit(site, NOW - timedelta(days=9), excluded=bot, asn=16509)
    await world.visit(site, asn=16509)

    overview = await stats.get_overview([lab], WEEK, ZoneInfo("UTC"))

    assert overview[lab.id].top_excluded_network == (14061, "DigitalOcean", 2)


async def test_overview_counts_the_last_day_and_the_week_before(world, stats) -> None:
    """Whatever the period, for the spike: the counted visits alone."""
    lab = await world.project("Lab")
    site = await world.site(lab, "lab.example.com")
    for hours in (1, 23):  # the last day
        await world.visit(site, NOW - timedelta(hours=hours))
    for days in (2, 7):  # the week before it
        await world.visit(site, NOW - timedelta(days=days))
    await world.visit(site, NOW - timedelta(days=9))  # before that
    await world.visit(site, NOW - timedelta(hours=2), excluded=ExcludedReason.HEADLESS)

    overview = await stats.get_overview(
        [lab], Period.last(timedelta(days=30), NOW), ZoneInfo("UTC")
    )

    assert (overview[lab.id].last_day, overview[lab.id].week_before) == (2, 2)


async def test_overview_splits_a_project_by_site(world, stats) -> None:
    lab = await world.project("Lab")
    a = await world.site(lab, "a.example.com")
    b = await world.site(lab, "b.example.com")
    await world.visit(a, NOW - timedelta(days=1), "/", "/x")
    await world.visit(a, NOW - timedelta(days=2), "/")
    await world.visit(b, NOW - timedelta(days=1), "/")
    await world.visit(b, NOW - timedelta(days=9), "/")  # the week before
    await world.visit(b, NOW - timedelta(days=1), excluded=ExcludedReason.HEADLESS)

    overview = await stats.get_overview(
        [lab], Period.last(timedelta(days=7), NOW), ZoneInfo("UTC")
    )

    a_site, b_site = overview[lab.id].sites
    assert [
        (s.hostname, s.visits, s.prev_visits, s.pageviews) for s in (a_site, b_site)
    ] == [
        ("a.example.com", 2, 0, 3),
        ("b.example.com", 1, 1, 1),
    ]
    assert (a_site.bounce_rate_pct, b_site.bounce_rate_pct) == (50, 100)
    assert (sum(a_site.spark), sum(a_site.spark_previous)) == (2, 0)
    assert (sum(b_site.spark), sum(b_site.spark_previous)) == (1, 1)
    assert len(a_site.spark) == len(b_site.spark_previous) == 8


async def test_overview_compared_with_a_year_earlier(world, stats) -> None:
    """The figures before, the left out and the trend of 52 weeks earlier."""
    lab = await world.project("Lab")
    site = await world.site(lab, "lab.example.com")
    year, day = timedelta(weeks=52), timedelta(days=1)
    await world.visit(site, NOW - timedelta(days=1), "/")
    await world.visit(site, NOW - timedelta(days=9), "/")  # the week before
    for _ in range(2):
        await world.visit(site, NOW - year - day, "/")
    await world.visit(site, NOW - year - day, excluded=ExcludedReason.BOT_UA)
    week = Period.last(timedelta(days=7), NOW)

    figures = (await stats.get_overview([lab], week, ZoneInfo("UTC"), "year"))[lab.id]

    assert (figures.visits, figures.previous.visits, figures.prev_excluded) == (1, 2, 1)
    assert (figures.spark_previous[-2], sum(figures.spark_previous)) == (2, 2)
    assert figures.sites[0].prev_visits == 2


async def test_a_site_that_moved_keeps_its_history_in_its_project(world, stats) -> None:
    """Before sites were per project, a hostname's site moved with its
    pattern, and its events stayed in the first project."""
    lab, shop = await world.project("Lab"), await world.project("Shop")
    site = await world.site(lab, "a.example.com")
    await world.visit(site)
    site.project_id = shop.id
    await world.db.flush()

    overview = await stats.get_overview([lab], WEEK, ZoneInfo("UTC"))

    assert [(s.hostname, s.visits, s.prev_visits) for s in overview[lab.id].sites] == [
        ("a.example.com", 1, 0)
    ]


async def test_visit_paths(world, stats) -> None:
    project = await world.project()
    site = await world.site(project, "a.example.com")
    long = await world.visit(site, NOW, "/start", "/b", "/c")
    short = await world.visit(site, NOW, "/only")

    paths = await stats.get_visit_paths([long.id, short.id])

    assert paths[long.id] == {
        "pages": 3,
        "entry": "/start",
        "referrer": "ref.example.org",
    }
    assert paths[short.id]["pages"] == 1


async def test_stats_count_what_was_left_out(world, stats) -> None:
    project = await world.project()
    site = await world.site(project, "a.example.com")
    await world.visit(site, NOW - timedelta(days=1), "/")
    await world.visit(
        site, NOW - timedelta(days=1), "/a", excluded=ExcludedReason.BOT_UA
    )
    await world.visit(
        site, NOW - timedelta(days=2), "/b", excluded=ExcludedReason.HEADLESS
    )

    everything = await stats.get_stats(project, WEEK)
    on_a = await stats.get_stats(project, WEEK, filters=Filters(page="/a"))

    assert everything.visits == 1
    assert everything.excluded == 2
    assert on_a.excluded == 1


async def test_entry_pages(world, stats) -> None:
    project = await world.project()
    site = await world.site(project, "a.example.com")
    await world.visit(site, NOW - timedelta(days=1), "/start", "/b")
    await world.visit(site, NOW - timedelta(days=1), "/b")
    await world.visit(
        site, NOW - timedelta(days=2), "/bot", excluded=ExcludedReason.BOT_UA
    )

    everything = await stats.get_stats(project, WEEK)
    through_b = await stats.get_stats(project, WEEK, filters=Filters(page="/b"))

    assert everything.entry_pages == [
        {"value": "/b", "count": 1},
        {"value": "/start", "count": 1},
    ]
    # The visits that saw /b, and where they began: not just /b.
    assert {row["value"] for row in through_b.entry_pages} == {"/b", "/start"}


async def test_exit_pages(world, stats) -> None:
    project = await world.project()
    site = await world.site(project, "a.example.com")
    await world.visit(site, NOW - timedelta(days=1), "/start", "/b")
    await world.visit(site, NOW - timedelta(days=1), "/b", "/end")
    await world.visit(
        site, NOW - timedelta(days=2), "/bot", excluded=ExcludedReason.BOT_UA
    )

    everything = await stats.get_stats(project, WEEK)
    from_start = await stats.get_stats(project, WEEK, filters=Filters(page="/start"))

    assert everything.exit_pages == [
        {"value": "/b", "count": 1},
        {"value": "/end", "count": 1},
    ]
    # The visits that saw /start, and where they ended.
    assert from_start.exit_pages == [{"value": "/b", "count": 1}]


async def test_campaigns(world, stats) -> None:
    project = await world.project()
    site = await world.site(project, "a.example.com")
    day = NOW - timedelta(days=1)
    spring = "utm_source=newsletter&utm_campaign=spring&utm_medium=email"
    await world.visit(site, day, "/", "/b", query=spring)
    await world.visit(site, day, "/", query=spring + "&x=1")
    await world.visit(site, day, "/", query="utm_source=chatgpt.com")
    await world.visit(site, day, "/", query="page=2")  # no campaign
    await world.visit(site, day, "/", query=spring, excluded=ExcludedReason.BOT_UA)

    stats_ = await stats.get_stats(project, WEEK)

    assert stats_.campaigns == [
        {"value": "spring (newsletter)", "count": 2},
        {"value": "chatgpt.com", "count": 1},
    ]


async def test_overview_of_no_projects(stats) -> None:
    assert await stats.get_overview([], WEEK, ZoneInfo("UTC")) == {}


async def test_visit_pages_never_repeat_a_visit(
    world, db_session: AsyncSession
) -> None:
    """Even when visits start at the same instant: the id breaks ties."""
    project = await world.project()
    site = await world.site(project, "a.example.com")
    for _ in range(7):
        await world.visit(site, NOW)

    repo = AsyncVisitRepository(session=db_session)
    page_one, total = await repo.get_many_and_count(
        LimitOffset(limit=4, offset=0), *NEWEST_VISITS_FIRST, project_id=project.id
    )
    page_two, _ = await repo.get_many_and_count(
        LimitOffset(limit=4, offset=4), *NEWEST_VISITS_FIRST, project_id=project.id
    )

    assert total == 7
    assert len({v.id for v in [*page_one, *page_two]}) == 7


async def test_filtering_report(world, stats) -> None:
    project = await world.project()
    site = await world.site(project, "a.example.com")
    for _ in range(3):
        await world.visit(site, NOW - timedelta(days=1))
    await world.visit(site, NOW - timedelta(days=1), excluded=ExcludedReason.BOT_UA)
    dc = await world.visit(
        site, NOW - timedelta(hours=1), excluded=ExcludedReason.DATACENTER
    )
    dc.asn, dc.asn_org = 16509, "AMAZON-02"
    await world.db.flush()
    await world.visit(site, NOW - timedelta(days=30), excluded=ExcludedReason.BOT_UA)

    report = await stats.get_filtering(project, WEEK)

    assert (report["total"], report["counted"]) == (5, 3)
    assert {r["reason"]: r["count"] for r in report["by_reason"]} == {
        ExcludedReason.BOT_UA: 1,
        ExcludedReason.DATACENTER: 1,
    }
    assert report["excluded_networks"] == [
        {"asn": 16509, "org": "AMAZON-02", "count": 1}
    ]
    assert report["counted_networks"] == []
    assert [v.excluded_reason for v in report["sample"]] == [
        ExcludedReason.DATACENTER,
        ExcludedReason.BOT_UA,
    ]


async def test_both_periods_figures_stay_apart(world, stats) -> None:
    project = await world.project()
    site = await world.site(project, "a.example.com")
    await world.visit(site, NOW - timedelta(days=1), "/")  # a bounce
    await world.visit(
        site, NOW - timedelta(days=8), "/", "/b", duration=timedelta(seconds=60)
    )

    result = await stats.get_stats(project, WEEK)
    previous = result.compare

    assert previous is not None
    assert (result.visits, result.pageviews) == (1, 1)
    assert result.bounce_rate_pct == 100
    assert result.avg_visit_duration == pytest.approx(0)
    assert (previous.visits, previous.pageviews) == (1, 2)
    assert previous.bounce_rate_pct == 0
    assert previous.avg_visit_duration == pytest.approx(60)
    assert previous.avg_load_time == pytest.approx(100)


async def test_empty_periods(world, stats) -> None:
    project = await world.project()

    result = await stats.get_stats(project, WEEK)

    assert (result.visits, result.pageviews) == (0, 0)
    assert result.bounce_rate_pct is None
    assert result.compare is not None
    assert result.compare.avg_visit_duration is None


@pytest.fixture
async def filtered_world(world) -> Project:
    """Two French desktop visits from Google, one German phone visit."""
    project = await world.project()
    a = await world.site(project, "a.example.com")
    b = await world.site(project, "b.example.com")
    await world.visit(a, NOW - timedelta(days=1), "/x", "/y")
    await world.visit(a, NOW - timedelta(days=2), "/y")
    german = await world.visit(b, NOW - timedelta(days=1), "/x", country="DE")
    german.device_type = DeviceType.PHONE
    await world.db.flush()
    return project


@pytest.mark.parametrize(
    ("filters", "visits", "pageviews"),
    [
        (Filters(), 3, 4),
        (Filters(page="/x"), 2, 2),  # visits that saw /x, and only /x views
        (Filters(country="DE"), 1, 1),
        (Filters(device="DESKTOP"), 2, 3),
        (Filters(referrer="ref.example.org"), 3, 3),  # entry page views only
        (Filters(site="b.example.com"), 1, 1),
        (Filters(page="/y", country="FR"), 2, 2),
        (Filters(page="/x", country="FR"), 1, 1),
        (Filters(country="IT"), 0, 0),
    ],
)
async def test_filters(
    filtered_world, stats, filters: Filters, visits: int, pageviews: int
) -> None:
    result = await stats.get_stats(filtered_world, WEEK, filters=filters)

    assert (result.visits, result.pageviews) == (visits, pageviews)
    assert sum(result.chart["visits"]) == visits


async def test_referrals_of_ai_assistants(world, stats) -> None:
    """One filter for them all; their links listed as any referrer's."""
    project = await world.project()
    site = await world.site(project, "a.example.com")
    for host in ("chatgpt.com", "perplexity.ai", "ref.example.org"):
        await world.visit(site, NOW - timedelta(days=1), "/x", referrer_host=host)

    result = await stats.get_stats(
        project, WEEK, filters=Filters(referrer=AI_ASSISTANTS)
    )

    assert result.visits == 2
    assert {row["value"] for row in result.referrer_urls} == {
        "https://www.chatgpt.com/a",
        "https://www.perplexity.ai/a",
    }


async def test_referrer_filter_lists_full_urls(filtered_world, stats) -> None:
    result = await stats.get_stats(
        filtered_world, WEEK, filters=Filters(referrer="ref.example.org")
    )

    assert result.referrer_urls == [
        {"value": "https://www.ref.example.org/a", "count": 3}
    ]


def test_filters_from_query() -> None:
    filters = Filters.from_query(
        {"country": "FR", "page": "/x", "event": "Signup", "range": "7d"}
    )

    assert filters == Filters(country="FR", page="/x", event="Signup")
    assert filters.active() == {"page": "/x", "country": "FR", "event": "Signup"}


async def test_custom_events(world, stats) -> None:
    """By name, with the visits that sent them; page views don't count them."""
    project = await world.project()
    site = await world.site(project, "a.example.com")
    at = NOW - timedelta(days=1)
    pro = await world.visit(site, at, "/", "/pricing")
    free = await world.visit(site, at, "/pricing")
    await world.visit(site, at, "/")
    bot = await world.visit(site, at, "/", excluded=ExcludedReason.BOT_UA)
    await world.event(pro, "Signup", at, plan="pro")
    await world.event(pro, "Signup", at, plan="pro")
    await world.event(free, "Signup", at, plan="free")
    await world.event(free, "Download", at)
    await world.event(bot, "Signup", at, plan="pro")

    report = await stats.get_stats(project, WEEK)
    signups = await stats.get_stats(project, WEEK, filters=Filters(event="Signup"))

    assert report.events == [
        {"value": "Signup", "count": 3, "visits": 2},
        {"value": "Download", "count": 1, "visits": 1},
    ]
    assert report.pageviews == 4
    assert report.event_properties == []  # no event filtered on
    assert (signups.visits, signups.pageviews) == (2, 3)
    assert signups.event_properties == [
        {
            "key": "plan",
            "rows": [{"value": "pro", "count": 2}, {"value": "free", "count": 1}],
        }
    ]


async def test_an_event_after_the_period_in_a_visit_inside_it(world, stats) -> None:
    """Events are bounded in time, as visits are, but a visit's events
    count with it, even those sent after the period ends."""
    project = await world.project()
    site = await world.site(project, "a.example.com")
    late = await world.visit(site, NOW - timedelta(minutes=1), "/")
    await world.event(late, "Signup", NOW + timedelta(minutes=5))
    await world.event(late, "Signup", NOW - timedelta(days=30))  # impossible, ignored

    report = await stats.get_stats(project, WEEK)

    assert report.events == [{"value": "Signup", "count": 1, "visits": 1}]


async def test_goals(world, stats, db_session) -> None:
    """Visits that saw a page, a page under a prefix, or sent an event, and
    their share of the counted visits, against the period before."""
    project = await world.project()
    site = await world.site(project, "a.example.com")
    day, week_before = NOW - timedelta(days=1), NOW - timedelta(days=8)
    await world.visit(site, day, "/", "/pricing")
    await world.visit(site, day, "/docs/install", "/docs/api")
    signup = await world.visit(site, day, "/")  # its custom event's path: /pricing
    await world.event(signup, "Signup", day)
    await world.visit(site, day, "/pricing", excluded=ExcludedReason.BOT_UA)
    await world.visit(site, week_before, "/pricing")
    for kind, value in [
        (GoalKind.PAGE, "/pricing"),
        (GoalKind.PAGE, "/docs/*"),
        (GoalKind.EVENT, "Signup"),
    ]:
        db_session.add(Goal(project_id=project.id, kind=kind, value=value))
    await db_session.flush()

    report = await stats.get_stats(project, WEEK)
    from_docs = await stats.get_stats(project, WEEK, filters=Filters(page="/docs/*"))

    rows = {row["goal"].value: row for row in report.goals}
    assert {v: (r["visits"], r["previous"]) for v, r in rows.items()} == {
        "/docs/*": (1, 0),
        "/pricing": (1, 1),  # not the bot, nor the custom event's page
        "Signup": (1, 0),
    }
    assert rows["/pricing"]["rate"] == pytest.approx(100 / 3)
    assert rows["/pricing"]["previous_rate"] == 100
    # A page prefix filters the report too.
    assert from_docs.visits == 1
    assert {r["goal"].value: r["visits"] for r in from_docs.goals}["/pricing"] == 0


async def test_overview_counts_conversions(world, stats, db_session) -> None:
    """The counted visits that reached any of their own project's goals,
    once each; None for a project without a goal."""
    shop, blog, docs = [await world.project(name) for name in ("Shop", "Blog", "Docs")]
    day = NOW - timedelta(days=1)
    shop_site = await world.site(shop, "shop.example.com")
    both = await world.visit(shop_site, day, "/pricing")
    await world.event(both, "Signup", day)
    await world.visit(shop_site, day, "/")
    await world.visit(shop_site, day, "/pricing", excluded=ExcludedReason.BOT_UA)
    await world.visit(await world.site(blog, "blog.example.com"), day, "/pricing")
    await world.visit(await world.site(docs, "docs.example.com"), day, "/pricing")
    for project, kind, value in [
        (shop, GoalKind.PAGE, "/pricing"),
        (shop, GoalKind.EVENT, "Signup"),
        (docs, GoalKind.PAGE, "/install"),
    ]:
        db_session.add(Goal(project_id=project.id, kind=kind, value=value))
    await db_session.flush()

    overview = await stats.get_overview([shop, blog, docs], WEEK, ZoneInfo("UTC"))

    assert [overview[p.id].conversions for p in (shop, blog, docs)] == [1, None, 0]


async def test_overview_combines_top_tables(world, stats) -> None:
    """Pages under their site's hostname, referrers and countries summed
    across projects; a consent-exempt project's small rows left out."""
    shop, blog = await world.project("Shop"), await world.project("Blog")
    private = await world.project("Private", consent_exempt=True)
    shop_site = await world.site(shop, "shop.example.com")
    blog_site = await world.site(blog, "blog.example.com")
    await world.visit(shop_site, NOW - timedelta(days=1), "/", "/cart")
    await world.visit(shop_site, NOW - timedelta(days=1), "/", country="DE")
    await world.visit(blog_site, NOW - timedelta(days=1), "/", referrer_host="")
    await world.visit(
        shop_site, NOW - timedelta(days=1), "/", excluded=ExcludedReason.BOT_UA
    )
    await world.visit(shop_site, NOW - timedelta(days=9), "/")  # before
    private_site = await world.site(private, "private.example.com")
    for _ in range(MIN_VISITS):
        await world.visit(private_site, NOW - timedelta(days=1), "/")
    await world.visit(private_site, NOW - timedelta(days=1), "/rare", country="LU")

    tables = await stats.get_combined([shop, blog, private], WEEK)

    rows = {name: [(r["value"], r["count"]) for r in t] for name, t in tables.items()}
    assert rows["pages"] == [
        ("private.example.com/", MIN_VISITS),
        ("shop.example.com/", 2),
        ("blog.example.com/", 1),
        ("shop.example.com/cart", 1),
    ]
    assert rows["referrers"] == [
        ("ref.example.org", MIN_VISITS + 3)
    ]  # first page views
    assert rows["countries"] == [("FR", MIN_VISITS + 2), ("DE", 1)]


async def test_overview_usual_range(world, stats) -> None:
    """Per day, the fewest and the most visits of the projects together on
    the same day of the 4 weeks before; a week without any left out."""
    shop, blog = await world.project("Shop"), await world.project("Blog")
    shop_site, blog_site = await world.site(shop), await world.site(blog)
    yesterday = NOW - timedelta(days=1)
    # The same day 1, 2 and 3 weeks before: 3, 1 and 2 visits; none 4 weeks before.
    for weeks, site, count in [
        (1, shop_site, 2),
        (1, blog_site, 1),
        (2, shop_site, 1),
        (3, blog_site, 2),
    ]:
        for _ in range(count):
            await world.visit(site, yesterday - timedelta(weeks=weeks), "/")
    new = await world.project("New")
    await world.visit(await world.site(new), yesterday - timedelta(weeks=1), "/")
    tz = ZoneInfo("UTC")

    usual = await stats.get_usual([shop, blog], WEEK, tz)
    one_week = await stats.get_usual([new], WEEK, tz)
    by_month = await stats.get_usual(
        [shop, blog], Period(NOW - timedelta(days=800), NOW), tz
    )

    assert len(usual) == len(time_buckets(WEEK, tz))
    assert usual[-2] == (1, 3)  # yesterday's
    assert usual[0] == (0, 0)
    assert one_week == []  # a week of visits only
    assert by_month == []


async def test_a_consent_exempt_report_holds_back_small_figures(
    world, stats, db_session
) -> None:
    """No row, filtered report, goal or comparison about fewer than
    MIN_VISITS visits; the project's totals stay whole."""
    project = await world.project(consent_exempt=True)
    site = await world.site(project, "a.example.com")
    day, week_before = NOW - timedelta(days=1), NOW - timedelta(days=8)
    for _ in range(MIN_VISITS):
        await world.visit(site, day, "/", query="utm_source=news")
    rare = await world.visit(site, day, "/rare", country="LU")
    await world.event(rare, "Signup", day)
    for _ in range(3):
        await world.visit(site, week_before, "/", country="DE")
    db_session.add(Goal(project_id=project.id, kind=GoalKind.PAGE, value="/rare"))
    await db_session.flush()

    report = await stats.get_stats(project, WEEK)
    luxembourg = await stats.get_stats(project, WEEK, filters=Filters(country="LU"))
    france = await stats.get_stats(project, WEEK, filters=Filters(country="FR"))
    pages = await stats.get_breakdown(project, WEEK, Filters(), "pages")

    assert report.compare is not None
    assert (report.visits, report.compare.visits) == (MIN_VISITS + 1, 3)
    assert report.pages == [{"value": "/", "count": MIN_VISITS}]
    assert report.country_visits == {"FR": MIN_VISITS}
    assert report.campaigns == []
    assert report.events == []
    assert (report.goals[0]["visits"], report.goals[0]["rate"]) == (None, None)
    assert luxembourg.held_back
    assert luxembourg.visits == 0
    # 10 visits from France, none the week before: shown, without a chart.
    assert (france.held_back, france.visits, france.chart) == (False, MIN_VISITS, {})
    # The share of each row is of every page view; 3 the week before: held back.
    assert pages.total == MIN_VISITS + 1
    assert pages.rows == [{"value": "/", "count": MIN_VISITS, "previous": None}]


async def test_a_page_prefix_keeps_its_case(world, stats) -> None:
    """As on PostgreSQL: LIKE ignores case on SQLite."""
    project = await world.project()
    site = await world.site(project, "a.example.com")
    await world.visit(site, NOW - timedelta(days=1), "/Docs/a")
    await world.visit(site, NOW - timedelta(days=1), "/docs/b")

    docs = await stats.get_stats(project, WEEK, filters=Filters(page="/docs/*"))

    assert docs.visits == 1


async def test_a_consent_exempt_project_holds_back_small_totals(
    world, stats, db_session
) -> None:
    """A filtered table's total, a rare page's flow, a site's visits and
    who is online: about fewer than MIN_VISITS visits, held back too."""
    project = await world.project(consent_exempt=True)
    site = await world.site(project, "a.example.com")
    shop = await world.site(project, "shop.example.com")
    day = NOW - timedelta(days=1)
    for _ in range(MIN_VISITS):
        await world.visit(site, day, "/")
    await world.visit(shop, day, "/rare", "/x", country="LU")
    await world.visit(site, NOW - timedelta(minutes=1), "/")  # online now
    await db_session.flush()

    luxembourg = await stats.get_breakdown(
        project, WEEK, Filters(country="LU"), "pages"
    )
    rare = await stats.get_flow(project, WEEK, Filters(page="/rare"))
    home = await stats.get_flow(project, WEEK, Filters(page="/"))
    overview = (await stats.get_overview([project], WEEK, ZoneInfo("UTC")))[project.id]
    report = await stats.get_stats(project, WEEK)

    assert (luxembourg.total, luxembourg.rows) == (None, [])
    assert (rare.views, rare.came_from, rare.went_to) == (None, [], [])
    assert home.views == MIN_VISITS + 1
    assert [s.hostname for s in overview.sites] == ["a.example.com"]
    assert overview.sites[0].prev_visits == 0  # nobody: nothing to hold back
    assert (overview.online, report.currently_online) == (None, None)


async def measured(world, db_session, site, seconds: float, **values) -> None:
    """A visit of one page view of "/" that lasted `seconds` and measured
    `values` (Event's columns)."""
    at = NOW - timedelta(days=1)
    visit = await world.visit(site, at, "/")
    await db_session.execute(
        update(Event)
        .where(Event.visit_id == visit.id)
        .values(last_seen_at=at + timedelta(seconds=seconds), **values)
    )


async def test_engagement(world, stats, db_session) -> None:
    """Medians of time and scroll, 75th percentiles of the rest, of the
    views that measured them; a page's time is capped at 30 minutes."""
    project = await world.project()
    site = await world.site(project, "a.example.com")
    await measured(world, db_session, site, 20, scroll=50, lcp_ms=1000, cls=0.3)
    await measured(world, db_session, site, 40, scroll=100, lcp_ms=2000)
    await measured(world, db_session, site, 7200, lcp_ms=5000, inp_ms=80)
    await measured(world, db_session, site, 0, load_time=900)
    await world.visit(site, NOW - timedelta(days=1), "/quiet")

    report = await stats.get_stats(project, WEEK)
    home = report.engagement["/"]

    assert home.time == 40  # of 20, 40 and 1800; the view of 0 s had no time
    assert home.scroll == 75
    assert home.lcp_ms == 3500
    # Loads of 100 ms (world.visit's) and 900.
    assert (home.inp_ms, home.cls, home.load_time) == (80, 0.3, 300)
    assert [home.tone(v) for v in ("lcp_ms", "inp_ms", "cls")] == [
        "warning",
        "success",
        "danger",
    ]
    assert report.engagement["/quiet"] == Engagement(load_time=100)


async def test_a_consent_exempt_project_holds_back_engagement(
    world, stats, db_session
) -> None:
    """A figure measured by fewer than MIN_VISITS visits isn't given."""
    project = await world.project(consent_exempt=True)
    site = await world.site(project, "a.example.com")
    for i in range(MIN_VISITS):
        await measured(world, db_session, site, 30, lcp_ms=1000 if i else None)

    home = (await stats.get_stats(project, WEEK)).engagement["/"]

    assert (home.time, home.lcp_ms) == (30, None)


async def mark_not_found(db_session, path: str, **values) -> None:
    await db_session.execute(
        update(Event).where(Event.path == path).values(not_found=True, **values)
    )


async def test_addresses_not_found(world, stats, db_session) -> None:
    """Each with what led there: the page before in the visit, else the
    referrer; and on the overview, for the bell."""
    project = await world.project()
    site = await world.site(project, "a.example.com")
    day = NOW - timedelta(days=1)
    for _ in range(2):
        await world.visit(site, day, "/blog", "/old")  # a broken link
    await world.visit(site, day, "/old")  # from ref.example.org
    await world.visit(site, day, "/old", referrer_host="")  # typed in
    await world.visit(site, day, "/fine")
    await mark_not_found(db_session, "/old")

    report = await stats.get_stats(project, WEEK)
    overview = await stats.get_overview([project], WEEK, ZoneInfo("UTC"))

    assert report.not_found == [
        NotFound("/old", 4, [("/blog", 2), ("https://www.ref.example.org/a", 1)])
    ]
    assert overview[project.id].not_found == (("/old", 4),)


async def test_a_consent_exempt_project_holds_back_small_sources(
    world, stats, db_session
) -> None:
    project = await world.project(consent_exempt=True)
    site = await world.site(project, "a.example.com")
    day = NOW - timedelta(days=1)
    for _ in range(MIN_VISITS):
        await world.visit(site, day, "/old")
    await world.visit(site, day, "/blog", "/old")
    # As the tracker keeps them in the mode: the referrer's site alone.
    await mark_not_found(db_session, "/old", referrer="")

    report = await stats.get_stats(project, WEEK)

    assert report.not_found == [
        NotFound("/old", MIN_VISITS + 1, [("ref.example.org", MIN_VISITS)])
    ]


async def test_compared_with_a_year_earlier_or_nothing(world, stats) -> None:
    """For a daily and an hourly range: the figures, the chart's ghost
    line and the tables follow the comparison chosen."""
    project = await world.project()
    site = await world.site(project, "a.example.com")
    day = timedelta(days=1)
    await world.visit(site, NOW - timedelta(hours=2), "/")
    await world.visit(site, NOW - timedelta(days=3), "/")  # the period before
    for _ in range(2):  # 52 weeks before the visit two hours ago
        await world.visit(site, NOW - timedelta(weeks=52, hours=2), "/")
    today = Period(NOW - day, NOW)

    for period in (WEEK, today):
        year = await stats.get_stats(project, period, compare="year")
        none = await stats.get_stats(project, period, compare="none")
        pages = await stats.get_breakdown(
            project, period, Filters(), "pages", compare="year"
        )

        assert year.compare is not None
        assert year.compare.visits == 2
        assert sum(year.chart_previous["visits"]) == 2
        # The hour (or day) a year earlier lines up with this one's.
        ghost, line = year.chart_previous["visits"], year.chart["visits"]
        assert ghost.index(2) == max(i for i, n in enumerate(line) if n)
        visits = 1 if period == today else 2
        assert pages.rows == [{"value": "/", "count": visits, "previous": 2}]
        assert (none.compare, none.chart_previous) == (None, {})
        assert none.visits == visits
    week_before = await stats.get_stats(project, WEEK)
    assert week_before.compare is not None
    assert week_before.compare.visits == 0
    nothing = await stats.get_breakdown(
        project, WEEK, Filters(), "pages", compare="none"
    )
    assert nothing.rows == [{"value": "/", "count": 2, "previous": None}]


async def test_a_year_earlier_overlapping_a_long_range(world, stats) -> None:
    """Over two years, a year earlier overlaps: a visit counts in both."""
    project = await world.project()
    site = await world.site(project, "a.example.com")
    await world.visit(site, NOW - timedelta(days=400), "/")
    period = Period(NOW - timedelta(days=730), NOW)

    report = await stats.get_stats(project, period, compare="year")

    assert report.visits == 1
    assert report.compare is not None
    assert report.compare.visits == 1


async def test_versions_screens_and_languages(world, stats, db_session) -> None:
    """Tables of what the tracker sends from 0.5 on, which filter the
    report; earlier visits, which have none, are left out."""
    project = await world.project()
    site = await world.site(project, "a.example.com")
    day = NOW - timedelta(days=1)
    recorded = [await world.visit(site, day, "/") for _ in range(3)]
    await world.visit(site, day, "/old")  # before 0.5: nothing recorded
    facts = [("131", "fr", "phone"), ("131", "fr", "desktop"), ("128", "de", "phone")]
    for visit, (version, language, screen) in zip(recorded, facts, strict=True):
        await db_session.execute(
            update(Visit)
            .where(Visit.id == visit.id)
            .values(
                browser_version=version,
                os_version="6",
                screen=screen,
                language=language,
            )
        )

    report = await stats.get_stats(project, WEEK)
    newest = await stats.get_stats(
        project, WEEK, filters=Filters(browser_version="Firefox 131")
    )
    phones = await stats.get_breakdown(
        project, WEEK, Filters(screen="phone"), "languages"
    )

    assert report.browser_versions == [
        {"value": "Firefox 131", "count": 2},
        {"value": "Firefox 128", "count": 1},
    ]
    assert report.system_versions == [{"value": "Linux 6", "count": 3}]
    assert report.screens == [
        {"value": "phone", "count": 2},
        {"value": "desktop", "count": 1},
    ]
    assert report.languages == [
        {"value": "fr", "count": 2},
        {"value": "de", "count": 1},
    ]
    assert newest.visits == 2
    assert [row["value"] for row in phones.rows] == ["de", "fr"]


async def test_campaign_parameters(world, stats) -> None:
    project = await world.project()
    site = await world.site(project, "a.example.com")
    day = NOW - timedelta(days=1)
    for medium in ("email", "email", "social"):
        await world.visit(
            site, day, "/", query=f"utm_source=news&utm_medium={medium}&utm_term=x"
        )

    report = await stats.get_stats(project, WEEK)
    contents = await stats.get_breakdown(project, WEEK, Filters(), "mediums")

    assert report.campaigns == [{"value": "news", "count": 3}]
    assert report.utm == {
        "mediums": [{"value": "email", "count": 2}, {"value": "social", "count": 1}],
        "terms": [{"value": "x", "count": 3}],
        "contents": [],
    }
    assert [(r["value"], r["count"]) for r in contents.rows] == [
        ("email", 2),
        ("social", 1),
    ]


async def test_page_flow(world, stats) -> None:
    """Where /pricing's views came from and went to, within each visit."""
    project = await world.project()
    site = await world.site(project, "a.example.com")
    day = NOW - timedelta(days=1)
    await world.visit(site, day, "/", "/pricing", "/signup")
    await world.visit(site, day, "/", "/pricing")  # left there
    await world.visit(site, day, "/pricing", "/")  # from ref.example.org
    await world.visit(site, day, "/pricing", referrer_host="")  # direct
    await world.visit(site, day, "/blog", "/signup")  # another page's flow

    flow = await stats.get_flow(project, WEEK, Filters(page="/pricing"))
    entries = await stats.get_flow(project, WEEK, Filters(page="/"))

    assert flow == Flow(
        4,
        [
            Step("page", "/", 2),
            Step("entry", "", 1),
            Step("entry", "https://www.ref.example.org/a", 1),
        ],
        [Step("exit", "", 2), Step("page", "/", 1), Step("page", "/signup", 1)],
    )
    assert entries.came_from == [
        Step("entry", "https://www.ref.example.org/a", 2),
        Step("page", "/pricing", 1),
    ]


async def test_funnels(world, stats, db_session) -> None:
    """Visits count at a step when they took the steps before it first."""
    project = await world.project()
    site = await world.site(project, "a.example.com")
    day = NOW - timedelta(days=1)
    # All three steps, the event last.
    done = await world.visit(site, day, "/pricing", "/docs/a", "/signup")
    await world.event(done, "Signup", day + timedelta(seconds=5))
    await world.visit(site, day, "/pricing", "/docs/b")  # two steps
    await world.visit(site, day, "/docs/a", "/pricing")  # out of order: one
    await world.visit(site, day, "/blog")  # none
    db_session.add(
        Funnel(
            project_id=project.id,
            name="Sign-up",
            steps=[["page", "/pricing"], ["page", "/docs/*"], ["event", "Signup"]],
        )
    )
    await db_session.flush()

    [report] = (await stats.get_stats(project, WEEK)).funnels

    assert report.funnel.name == "Sign-up"
    assert report.visits == [3, 2, 1]


async def test_a_consent_exempt_project_holds_back_small_steps(
    world, stats, db_session
) -> None:
    project = await world.project(consent_exempt=True)
    site = await world.site(project, "a.example.com")
    day = NOW - timedelta(days=1)
    for _ in range(3):
        await world.visit(site, day, "/a", "/b", "/c")
    for _ in range(MIN_VISITS - 3):
        await world.visit(site, day, "/a", "/b")
    db_session.add(
        Funnel(
            project_id=project.id,
            name="Few",
            steps=[["page", "/a"], ["page", "/b"], ["page", "/c"]],
        )
    )
    await db_session.flush()

    [report] = await stats.get_funnels(project, WEEK, Filters())

    # 10 took /a and /b; 3 went on to /c: held back.
    assert report.visits == [MIN_VISITS, MIN_VISITS, None]
