"""A project's labels, as the settings' form gives them."""

from __future__ import annotations

import pytest

from passerby.projects.models import MAX_LABEL
from passerby.web.forms import MAX_LABELS, FormError, parse_labels


@pytest.mark.parametrize(
    ("texts", "in_use", "labels"),
    [
        ([""], [], []),
        (["Clients", ""], [], ["Clients"]),
        (["", "  own   sites , Clients,, "], [], ["Clients", "own sites"]),
        (["Clients", "clients, CLIENTS"], [], ["Clients"]),
        (["", "clients"], ["Clients"], ["Clients"]),  # spelled as in use
        (["", "ÉTÉ"], ["été"], ["été"]),
    ],
)
def test_parse_labels(texts: list[str], in_use: list[str], labels: list[str]) -> None:
    assert parse_labels(texts, in_use) == labels


@pytest.mark.parametrize(
    "text",
    ["x" * (MAX_LABEL + 1), ",".join(str(i) for i in range(MAX_LABELS + 1))],
)
def test_too_long_or_too_many(text: str) -> None:
    with pytest.raises(FormError):
        parse_labels([text], [])
