"""The overview's problem rules."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from passerby.reporting.attention import Problem, project_problems, worst
from passerby.reporting.stats import Overview, Summary

NOW = datetime(2026, 11, 11, 12, 0, tzinfo=UTC)


def figures(
    visits: int = 100,
    before: int = 100,
    excluded: int = 0,
    excluded_before: int = 0,
    last_seen: datetime | None = NOW,
    network: tuple[int, str, int] | None = None,
) -> Overview:
    return Overview(
        visits=visits,
        previous=Summary(visits=before),
        excluded=excluded,
        prev_excluded=excluded_before,
        last_seen=last_seen,
        top_excluded_network=network,
    )


def titles(problems: list[Problem]) -> list[str]:
    return [problem.title for problem in problems]


def test_a_steady_project_has_no_problem() -> None:
    assert project_problems(figures(), NOW, "UTC") == []


def test_a_project_never_visited_has_no_problem() -> None:
    assert project_problems(figures(0, 0, last_seen=None), NOW, "UTC") == []


def test_silence() -> None:
    quiet = figures(0, 50, last_seen=NOW - timedelta(days=9, hours=2))

    [problem] = project_problems(quiet, NOW, "Europe/Paris")

    assert problem.tone == "danger"
    assert problem.title == "No traffic for 9 days"
    assert problem.detail == "Tracker removed or broken? Last visit 2 Nov 11:00"


def test_an_abandoned_project_is_no_news() -> None:
    abandoned = figures(0, 0, last_seen=NOW - timedelta(days=476))
    assert project_problems(abandoned, NOW, "UTC") == []


def test_a_day_without_visits_is_not_silence() -> None:
    assert (
        project_problems(figures(last_seen=NOW - timedelta(days=1)), NOW, "UTC") == []
    )


def test_traffic_drop() -> None:
    assert titles(project_problems(figures(19, 52), NOW, "UTC")) == ["Traffic down 63%"]
    assert project_problems(figures(30, 52), NOW, "UTC") == []  # down 42%
    assert project_problems(figures(2, 10), NOW, "UTC") == []  # too few to say


def test_a_spike_against_the_week_before() -> None:
    """From the last 24 hours, whatever the period: a day lost in a week."""
    spike = replace(figures(), last_day=180, week_before=350)  # 50 a day

    [problem] = project_problems(spike, NOW, "UTC")

    assert (problem.kind, problem.tone) == ("spike", "info")
    assert problem.title == "Traffic 4\u00d7 the usual"
    assert problem.detail == (
        "180 visits in the last 24 hours, against 50 a day in the week before"
    )


def test_a_first_busy_day_is_a_spike() -> None:
    [problem] = project_problems(replace(figures(), last_day=60), NOW, "UTC")
    assert problem.title == "Traffic up"
    assert (
        problem.detail
        == "60 visits in the last 24 hours, against none in the week before"
    )


def test_a_busy_day_as_usual_is_no_spike() -> None:
    assert (
        project_problems(replace(figures(), last_day=140, week_before=350), NOW, "UTC")
        == []
    )
    assert (
        project_problems(replace(figures(), last_day=40, week_before=7), NOW, "UTC")
        == []
    )  # too few


def test_a_surge_of_visits_left_out_names_the_main_network() -> None:
    surge = figures(
        54, 50, excluded=140, excluded_before=50, network=(14061, "DigitalOcean", 30)
    )

    [problem] = project_problems(surge, NOW, "UTC")

    assert (problem.kind, problem.title) == ("surge", "Left out up 180%")
    assert problem.detail == (
        "140 visits left out, against 50 in the period before; mostly AS14061 "
        "(DigitalOcean)"
    )


def test_visits_left_out_where_there_were_none() -> None:
    [problem] = project_problems(figures(excluded=25), NOW, "UTC")

    assert problem.title == "Visits left out"
    assert problem.detail == "25 visits left out, none in the period before"


def test_many_bots_as_usual_are_no_surge() -> None:
    """Most sites get as many bots as people: only a rise is news."""
    assert (
        project_problems(figures(excluded=900, excluded_before=800), NOW, "UTC") == []
    )
    assert project_problems(figures(excluded=15), NOW, "UTC") == []  # too few
    assert project_problems(figures(excluded=19, excluded_before=5), NOW, "UTC") == []


def test_addresses_not_found() -> None:
    """Counted from 10 views in the week, as one problem per project."""
    one = replace(figures(), not_found=(("/old", 12), ("/typo", 9)))
    two = replace(figures(), not_found=(("/old", 40), ("/gone", 10)))

    [problem] = project_problems(one, NOW, "UTC")

    assert (problem.kind, problem.title) == ("not-found", "/old not found")
    assert problem.detail.startswith("12 views of /old;")
    assert titles(project_problems(two, NOW, "UTC")) == ["2 addresses not found"]
    few = replace(figures(), not_found=(("/typo", 9),))
    assert project_problems(few, NOW, "UTC") == []


def test_problem_keys() -> None:
    """A dismissal names the project and the kind of problem, not its figures."""
    [drop] = project_problems(figures(19, 52), NOW, "UTC")
    assert drop.key("p1") == "p1:drop"


def test_worst() -> None:
    danger = Problem("silence", "danger", "", "")
    warning = Problem("drop", "warning", "", "")
    assert worst([warning, danger]) == 0
    assert worst([warning]) == 1
    assert worst([]) == 2
