"""What a goal may be, as the settings check it."""

from __future__ import annotations

import pytest

from app.reporting.models import GoalKind
from app.web.forms import FormError
from app.web.routes.goals import GoalForm, parse_goal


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
