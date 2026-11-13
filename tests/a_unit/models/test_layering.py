"""Architecture rules for the models layer.

See https://github.com/jwbargsten/pytest-archon
"""

from __future__ import annotations

from pytest_archon import archrule


def test_models_do_not_import_the_web_layer() -> None:
    """Models sit below the web app; importing it recreates the old cycle."""
    (
        archrule("Models must not import the web layer")
        .match("app.models*")
        .should_not_import("app.litestar_app*")
        .check("app")
    )
