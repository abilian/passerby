"""Template helpers: formatting, change values, sparklines, the chart."""

from __future__ import annotations

import html
import json
import re
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from passerby.filtering.models import ExcludedReason
from passerby.projects.models import Project
from passerby.text import DASH, duration
from passerby.web.ui import (
    MENU_PROJECTS,
    REASONS,
    Asset,
    Sidebar,
    asset,
    bucket_span,
    change,
    chart,
    chart_ticks,
    country_name,
    flag,
    icon,
    num,
    points_change,
    project_pages,
    spark,
    value_label,
    when,
)


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (0, "0"),
        (12345, "12,345"),
        (123_456, "123k"),
        (999_600, "1.0M"),  # not 1000k
        (1_234_567, "1.2M"),
    ],
)
def test_num(value: float, text: str) -> None:
    assert num(value) == text


@pytest.mark.parametrize(
    ("seconds", "text"), [(None, DASH), (42, "42s"), (72.4, "1m 12s"), (600, "10m 00s")]
)
def test_duration(seconds: float | None, text: str) -> None:
    assert duration(seconds) == text


def test_change_is_toned_by_good_or_bad_not_direction() -> None:
    assert "abl-tone-success" in change(110, 100)
    assert "abl-tone-danger" in change(110, 100, up_is_good=False)
    assert "abl-tone-danger" in change(80, 100)


def test_small_changes_stay_neutral() -> None:
    assert "abl-tone-neutral" in change(103, 100)  # under 5%
    assert "abl-tone-neutral" in change(8, 5)  # +60%, but of 5 visits


def test_change_without_a_previous_value() -> None:
    assert ">new<" in change(12, 0)
    assert change(0, 0) == ""


def test_no_change_for_a_held_back_figure() -> None:
    assert change(12, None) == ""
    assert change(None, 12) == ""


def test_points_change() -> None:
    assert "↓ 3 pts" in points_change(61, 64, up_is_good=False)
    assert "abl-tone-success" in points_change(61, 64, up_is_good=False)
    assert points_change(None, 64, up_is_good=False) == ""


def test_spark_draws_both_periods_on_one_scale() -> None:
    lines = re.findall(r'polyline points="([^"]+)"', spark([0, 5, 10], [20, 0]))
    # The period before first, under the period's: the highest value of
    # either is the top, the bottom is 0.
    assert lines == ["0.0,1.0 100.0,24.0", "0.0,24.0 50.0,18.2 100.0,12.5"]
    assert 'aria-hidden="true"' in spark([1])
    assert 'aria-label="Visits &lt;7 days&gt;"' in spark([1], label="Visits <7 days>")


def test_spark_of_one_point_or_none() -> None:
    assert 'points="0.0,1.0 100.0,1.0"' in spark([3])  # a level line
    assert "polyline" not in spark([])


def test_chart_escapes_its_labels() -> None:
    html = chart([1, 2, 3], [1, 1, 1], ["<b>", "x"])
    assert "&lt;b&gt;" in html
    assert "<b>" not in html


def test_chart_dashes_the_last_bucket_only_when_it_is_still_filling() -> None:
    assert 'stroke-dasharray="3 4"' in chart([1, 2, 3], [], [], partial_last=True)
    assert 'stroke-dasharray="3 4"' not in chart([1, 2, 3], [], [])


@pytest.mark.parametrize("series", [[], [5], [0, 0, 0]])
def test_chart_of_little_or_nothing(series: list[float]) -> None:
    assert "<svg" in chart(series, series, [], partial_last=True)


def test_chart_peak_names_its_unit() -> None:
    assert "Peak 3 visits an hour" in chart([1, 3], [], [], unit="hour")
    assert "Peak 3 visits a day" in chart([1, 3], [], [])


@pytest.mark.parametrize(
    ("iso", "unit", "span"),
    [
        (
            "2026-03-03T14:00:00+01:00",
            "hour",
            ("Tue 3 Mar, 14:00", "2026-03-03", "2026-03-03"),
        ),
        ("2026-03-03", "day", ("Tue 3 Mar 2026", "2026-03-03", "2026-03-03")),
        ("2024-02-01", "month", ("February 2024", "2024-02-01", "2024-02-29")),
    ],
)
def test_bucket_span_names_a_point_and_the_days_it_covers(
    iso: str, unit: str, span: tuple[str, str, str]
) -> None:
    assert bucket_span(iso, unit) == span


def test_chart_gives_its_points_to_the_script() -> None:
    drawn = chart(
        [3, 5],
        [4],
        [],
        buckets=["2026-03-02", "2026-03-03"],
        compared="the period before",
        partial_last=True,
        usual=[(2, 6)],
    )
    found = re.search(r'data-aa-chart="([^"]*)"', drawn)
    assert found
    data = json.loads(html.unescape(found.group(1)))
    assert data["compared"] == "the period before"
    assert data["points"] == [
        ["Mon 2 Mar 2026", "2026-03-02", "2026-03-02", 3, 4, [2, 6]],
        ["Tue 3 Mar 2026 (so far)", "2026-03-03", "2026-03-03", 5, None, None],
    ]


def test_chart_draws_the_usual_range_behind_its_lines() -> None:
    """A band along the highs, back along the lows, on a scale that holds
    them; none for a single point."""
    drawn = chart([10, 10], [], [], usual=[(20, 100), (40, 60)])
    assert '<path d="M0.0,0.0 L1000.0,96.0 L1000.0,144.0 L0.0,192.0 Z"' in drawn
    assert '<span style="--at: 0%">100</span>' in drawn  # the top: the band's
    alone = chart([10], [], [], usual=[(20, 100)])
    assert alone.count('fill-opacity=".12"') == 1  # the area only


def test_chart_without_buckets_has_nothing_to_point_at() -> None:
    assert "data-aa-chart" not in chart([1, 2], [], [])


@pytest.mark.parametrize(
    ("code", "emoji"), [("FR", "🇫🇷"), ("fr", "🇫🇷"), ("", ""), (None, ""), ("F1", "")]
)
def test_flag(code: str | None, emoji: str) -> None:
    assert flag(code) == emoji


def test_icon_carries_its_classes_and_hides_from_screen_readers() -> None:
    html = icon("filter", "abl-icon big")
    assert html.startswith("<svg")
    assert 'class="abl-icon big" aria-hidden="true"' in html


def test_when_is_local_and_drops_this_year() -> None:
    moment = datetime(2026, 11, 11, 9, 2, tzinfo=UTC)
    now = datetime(2026, 12, 1, tzinfo=UTC)
    assert when(moment, "Europe/Paris", now) == "11 Nov 10:02"
    assert when(moment, "Europe/Paris", datetime(2027, 1, 2, tzinfo=UTC)) == (
        "11 Nov 2026 10:02"
    )


def test_every_exclusion_reason_has_words() -> None:
    assert {reason.value for reason in ExcludedReason} == set(REASONS)


@pytest.mark.parametrize(
    ("code", "name"),
    [
        ("FR", "France"),
        ("ru", "Russian Federation"),
        ("KR", "South Korea"),
        ("XX", "XX"),
        ("", ""),
    ],
)
def test_country_name(code: str, name: str) -> None:
    assert country_name(code) == name


def sidebar(**roles: bool) -> Sidebar:
    with_icon = Project(id=uuid4(), name="Lab", icon_version="abc")
    without = Project(id=uuid4(), name="Docs", icon_version="")
    return Sidebar(
        projects=[with_icon, without],
        is_staff=roles.get("staff", False),
        archived=[],
        is_superuser=roles.get("superuser", False),
    )


def test_the_menu_by_role() -> None:
    def sections(menu: Sidebar) -> list[str | None]:
        return [group["section"] for group in menu.nav("/dashboard/")]

    def admin_labels(menu: Sidebar) -> list[str]:
        return [entry["label"] for entry in menu.nav("/dashboard/")[-1]["items"]]

    assert sections(sidebar()) == [None, "Projects"]
    theirs = Project(id=uuid4(), name="Theirs", icon_version="")
    shared = Sidebar(projects=[], is_staff=False, archived=[], shared=[theirs])
    assert sections(shared) == [None, "Projects", "Shared with you"]
    assert admin_labels(sidebar(staff=True)) == [
        "Unclaimed hostnames",
        "Instance health",
    ]
    assert "Users" in admin_labels(sidebar(staff=True, superuser=True))


def test_projects_in_the_menu_show_their_favicon() -> None:
    lab, docs = sidebar().nav("/dashboard/")[1]["items"]

    assert lab["image"].endswith("/icon/abc")
    assert docs["image"] == ""  # its initial, then


def test_a_long_menu_lists_the_starred_projects_only() -> None:
    def labels(menu: Sidebar) -> list[str]:
        return [entry["label"] for entry in menu.nav("/dashboard/")[1]["items"]]

    many = [Project(id=uuid4(), name=f"P{i:02}") for i in range(MENU_PROJECTS + 3)]
    old = Project(id=uuid4(), name="Old")
    few = Sidebar(projects=many[:MENU_PROJECTS], is_staff=False, archived=[])
    unstarred = Sidebar(projects=many, is_staff=False, archived=[])
    # Starred: two of them; then all of them, the last ones latest.
    two = Sidebar(
        projects=many, is_staff=False, archived=[], stars=[many[5].id, many[2].id]
    )
    every = Sidebar(
        projects=many, is_staff=False, archived=[old], stars=[p.id for p in many][::-1]
    )

    assert labels(few) == [p.name for p in many[:MENU_PROJECTS]]
    assert few.more == []
    assert labels(unstarred) == [
        *(p.name for p in many[:MENU_PROJECTS]),
        "More projects",
    ]
    assert labels(two) == ["P02", "P05", "More projects"]
    assert labels(every) == [*(p.name for p in many[3:]), "More projects"]

    def more(menu: Sidebar) -> list[str]:
        return [entry["label"] for entry in menu.more]

    assert more(unstarred) == ["P06", "P07", "P08"]
    assert more(two) == [p.name for p in many if p.name not in ("P02", "P05")]
    assert more(every) == ["P00", "P01", "P02"]  # not the archived one


def test_more_projects_includes_those_shared() -> None:
    mine = [Project(id=uuid4(), name=f"M{i}") for i in range(2)]
    theirs = [Project(id=uuid4(), name=f"T{i}") for i in range(MENU_PROJECTS + 1)]
    menu = Sidebar(projects=mine, is_staff=False, archived=[], shared=theirs)

    assert [entry["label"] for entry in menu.more] == [f"T{MENU_PROJECTS}"]
    assert menu.nav("/dashboard/")[1]["items"][-1]["label"] == "More projects"


def test_a_project_page_belongs_to_its_menu_entry() -> None:
    menu = sidebar()
    project = "/projects/0b9e8c1e-5d1c-4c7a-9a52-3f1e2d4c5b6a/"

    assert menu.current(project + "filtering/") == project + "filtering/"
    assert menu.current(project + "settings/privacy/") == project + "settings/"
    assert menu.current(project + "all/pages/") == project
    assert menu.current(project) == project
    assert menu.current("/projects/create/") == "/projects/create/"
    assert menu.current("/admin/users/") == "/admin/users/"


def test_each_page_of_a_project_is_its_own_menu_entry() -> None:
    menu = sidebar()
    project = Project(id=uuid4(), name="P", consent_exempt=False)

    for page in project_pages(project):
        assert menu.current(page["href"]) == page["href"], page["label"]


def test_the_menu_lists_the_labels_under_the_overview() -> None:
    menu = sidebar()
    lab, docs = menu.projects
    old = Project(id=uuid4(), name="Old")
    menu.archived.append(old)
    menu.labels.update(
        {lab.id: ["R&D", "Clients"], docs.id: ["Clients"], old.id: ["Past"]}
    )

    overview, *labels = menu.nav("/dashboard/")[0]["items"]

    assert overview["label"] == "Overview"
    # Once each, by name; not the archived projects' own.
    assert [entry["label"] for entry in labels] == ["Clients", "R&D"]
    assert labels[1]["href"] == "/dashboard/?label=R%26D"
    assert menu.current("/dashboard/", "R&D") == labels[1]["href"]
    assert menu.current("/dashboard/", "clients") == labels[0]["href"]
    assert menu.current("/dashboard/") == "/dashboard/"
    assert menu.current("/account/", "Clients") == "/account/"


def test_the_menu_lists_the_pages_of_ones_own_project() -> None:
    menu = sidebar()
    lab = menu.projects[0]
    exempt = Project(id=uuid4(), name="Exempt", consent_exempt=True)
    menu.archived.append(exempt)

    def pages(path: str) -> list[str]:
        return [entry["label"] for entry in menu.nav(path)[1]["items"]]

    assert pages(f"/projects/{lab.id}/settings/alerts/") == [
        "Report",
        "Live",
        "Visits",
        "Excluded traffic",
        "Settings",
    ]
    assert pages(f"/projects/{exempt.id}/") == [
        "Report",
        "Live",
        "Excluded traffic",
        "Settings",
    ]
    assert menu.nav(f"/projects/{uuid4()}/")[1]["section"] == "Projects"  # not theirs


@pytest.mark.parametrize(
    ("peak", "labels"),
    [
        (0, ["0", "1", "2", "3", "4"]),
        (3, ["0", "1", "2", "3", "4"]),
        (548, ["0", "150", "300", "450", "600"]),
        (9642, ["0", "2.5k", "5k", "7.5k", "10k"]),
    ],
)
def test_the_chart_has_a_round_scale(peak: int, labels: list[str]) -> None:
    html = chart([0, peak], [], [])

    assert re.findall(r'--at: \d+%">([^<]+)<', html) == labels


def test_static_urls_change_with_the_files() -> None:
    """A fingerprint of the content, so browsers never keep a stale copy."""
    url = asset("theme.css")

    assert re.fullmatch(r"/static/theme\.css\?v=[0-9a-f]{12}", url)
    assert str(Asset("theme.css")) == url


def test_month_ticks() -> None:
    months = [
        f"{year}-{month:02}-01" for year in (2025, 2026) for month in range(1, 13)
    ]
    assert chart_ticks(months[:-1], "month", live=True) == [
        "Jan 2025", "Aug 2025", "Apr 2026", "This month (so far)",
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("key", "value", "label"),
    [
        ("country", "FR", "🇫🇷 France"),
        ("language", "fr", "French"),
        ("language", "fil", "Filipino"),
        ("language", "zz", "zz"),
        ("screen", "phone", "Phone"),
        ("browser_version", "Firefox 131", "Firefox 131"),
    ],
)
def test_value_label(key: str, value: str, label: str) -> None:
    assert value_label(key, value) == label
