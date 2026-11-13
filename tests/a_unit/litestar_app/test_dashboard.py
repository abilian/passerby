"""The overview's sorting and totals."""

from __future__ import annotations

from app.litestar_app.routes.dashboard import change_ratio, sort_rows, totals
from app.litestar_app.services.stats import Overview, Summary


def figures(
    visits: int, before: int, bounce: float | None = 50.0, duration: float = 60.0
) -> Overview:
    return Overview(
        visits=visits,
        pageviews=visits * 2,
        pageviews_per_visit=2.0 if visits else None,
        avg_visit_duration=duration if visits else None,
        bounce_rate_pct=bounce,
        excluded=1,
        prev_excluded=2,
        online=1,
        spark=(1, 2),
        previous=Summary(visits=before, pageviews=before, bounce_rate_pct=bounce),
    )


def test_change_ratio() -> None:
    assert change_ratio(figures(130, 100)) == 1.3
    assert change_ratio(figures(5, 0)) == 2.0  # new
    assert change_ratio(figures(0, 0)) == 1.0  # nothing either way


def test_sorting_by_traffic_or_by_size_of_change() -> None:
    steady = {"name": "steady", "stats": figures(1000, 1000)}
    falling = {"name": "falling", "stats": figures(10, 100)}
    rising = {"name": "rising", "stats": figures(300, 200)}
    rows = [steady, falling, rising]

    assert [r["name"] for r in sort_rows(rows, "visits")] == [
        "steady",
        "rising",
        "falling",
    ]
    assert [r["name"] for r in sort_rows(rows, "change")] == [
        "falling",  # -90%
        "rising",  # +50%
        "steady",
    ]


def test_reversed_sorts_and_stars_first() -> None:
    big = {"name": "big", "stats": figures(1000, 1000)}
    small = {"name": "small", "stats": figures(10, 10)}
    starred = {"name": "starred", "stats": figures(100, 100), "starred": True}
    empty = {"name": "empty", "stats": figures(0, 0, bounce=None)}
    rows = [big, small, starred, empty]

    def names(sort: str) -> list[str]:
        return [r["name"] for r in sort_rows(rows, sort)]

    assert names("visits") == ["starred", "big", "small", "empty"]
    assert names("-visits") == ["starred", "empty", "small", "big"]
    # Without a bounce rate (no visits), last whatever the order asked.
    assert names("bounce")[-1] == names("-bounce")[-1] == "empty"
    assert names("nonsense") == names("visits")


def test_totals_weight_the_bounce_rate_by_visits() -> None:
    total = totals(
        [
            figures(300, 100, bounce=20.0, duration=30.0),
            figures(100, 100, bounce=60.0, duration=90.0),
        ]
    )

    assert total.avg_visit_duration == 45.0  # (300 * 30 + 100 * 90) / 400
    assert total.pageviews_per_visit == 2.0

    assert total.visits == 400
    assert total.previous.visits == 200
    assert total.bounce_rate_pct == 30.0  # (300 * 20 + 100 * 60) / 400
    assert total.spark == (2, 4)
    assert (total.excluded, total.prev_excluded, total.online) == (2, 4, 2)


def test_totals_of_nothing() -> None:
    total = totals([figures(0, 0, bounce=None)])

    assert total.bounce_rate_pct is None
    assert total.previous.bounce_rate_pct is None
