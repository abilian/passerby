"""What a goal or a funnel may be, as the settings check them."""

from __future__ import annotations

import pytest

from passerby.reporting.models import GoalKind
from passerby.web.forms import FormError
from passerby.web.routes.goals import (
    FunnelForm,
    GoalForm,
    parse_funnel,
    parse_goal,
    parse_segment,
)


@pytest.mark.parametrize(
    ("kind", "value", "parsed"),
    [
        ("page", " /pricing ", (GoalKind.PAGE, "/pricing")),
        ("page", "/docs/*", (GoalKind.PAGE, "/docs/*")),
        ("event", "Signup", (GoalKind.EVENT, "Signup")),
    ],
)
def test_goals_accepted(kind: str, value: str, parsed: tuple[GoalKind, str]) -> None:
    assert parse_goal(GoalForm(kind, value)) == parsed


@pytest.mark.parametrize(
    ("kind", "value"),
    [
        ("page", "pricing"),  # not a path
        ("page", "/do*cs/"),  # a star inside
        ("page", "/" + "x" * 255),
        ("event", ""),
        ("event", "x" * 65),
        ("visit", "/pricing"),
    ],
)
def test_goals_refused(kind: str, value: str) -> None:
    with pytest.raises(FormError):
        parse_goal(GoalForm(kind, value))


def test_a_funnel_accepted() -> None:
    form = FunnelForm(" Sign-up ", "/pricing\n\n /docs/* \r\nSignup\n")

    assert parse_funnel(form) == (
        "Sign-up",
        [["page", "/pricing"], ["page", "/docs/*"], ["event", "Signup"]],
    )


@pytest.mark.parametrize(
    ("name", "steps"),
    [
        ("", "/a\n/b"),  # no name
        ("x" * 101, "/a\n/b"),
        ("One step", "/a"),
        ("Seven steps", "\n".join(f"/{i}" for i in range(7))),
        ("A bad page", "/a\n/do*cs/"),
    ],
)
def test_funnels_refused(name: str, steps: str) -> None:
    with pytest.raises(FormError):
        parse_funnel(FunnelForm(name, steps))


def test_a_segment_keeps_the_filters_alone() -> None:
    form = {"name": " Mobile ", "device": "MOBILE", "range": "7d", "q": "x"}

    assert parse_segment(form) == ("Mobile", {"device": "MOBILE"})


@pytest.mark.parametrize(
    "form",
    [
        {"name": "", "device": "MOBILE"},
        {"name": "x" * 101, "device": "MOBILE"},
        {"name": "Nothing", "range": "7d"},  # no filter
        {"name": "Long", "page": "/" + "x" * 255},
    ],
)
def test_segments_refused(form: dict[str, str]) -> None:
    with pytest.raises(FormError):
        parse_segment(form)
