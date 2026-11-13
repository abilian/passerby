"""A custom event's properties, as the tracker endpoint keeps them."""

from __future__ import annotations

from app.litestar_app.routes.tracker import (
    MAX_PROPERTIES,
    MAX_PROPERTY_VALUE,
    event_properties,
)


def test_scalars_become_strings() -> None:
    assert event_properties({"plan": " pro ", "seats": 3, "trial": True}) == {
        "plan": "pro",
        "seats": "3",
        "trial": "true",
    }


def test_what_isnt_kept() -> None:
    nested = {"user": {"email": "a@b.c"}, "tags": ["x"], "none": None, "": "x"}

    assert event_properties(nested) == {}
    assert event_properties("plan=pro") == {}
    assert event_properties({"blank": "  "}) == {}


def test_limits() -> None:
    many = {f"k{i}": "v" for i in range(MAX_PROPERTIES + 5)}

    assert len(event_properties(many)) == MAX_PROPERTIES
    assert len(event_properties({"k": "x" * 1000})["k"]) == MAX_PROPERTY_VALUE
