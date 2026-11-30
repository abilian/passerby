"""The packages named after the domain, and which may import which
(notes/adrs/002-packages-by-domain.md).

See https://github.com/jwbargsten/pytest-archon
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pytest_archon import archrule

# From the bottom up. A package imports only from the layers below its own:
# never from above, nor from a neighbour on its layer.
LAYERS = [
    ["app.db", "app.config", "app.text", "app.net"],
    ["app.mail"],
    ["app.accounts"],
    ["app.projects"],
    ["app.organizations", "app.sharing", "app.filtering"],
    ["app.tracking", "app.liveness"],
    ["app.reporting", "app.imports", "app.housekeeping"],
    ["app.alerts", "app.demo"],
    ["app.worker"],
    ["app.web", "app.cli"],
]
# Run by Alembic, apart from the app: it imports what the schema needs.
UNLAYERED = {"app.migrations"}


def test_every_package_has_its_layer() -> None:
    """A new package, or module, gets a rule the day it appears."""
    root = Path(__file__).resolve().parents[2] / "src" / "app"
    found = {
        f"app.{path.stem}"
        for path in root.iterdir()
        if (path.is_dir() and (path / "__init__.py").exists())
        or (path.suffix == ".py" and path.stem != "__init__")
    }
    assert found - UNLAYERED == {p for layer in LAYERS for p in layer}


def forbidden(package: str) -> list[str]:
    level = next(i for i, layer in enumerate(LAYERS) if package in layer)
    return [other for layer in LAYERS[level:] for other in layer if other != package]


@pytest.mark.parametrize("package", [p for layer in LAYERS for p in layer])
def test_imports_only_from_the_layers_below(package: str) -> None:
    (
        archrule(f"{package} imports only from the layers below its own")
        .match(package, f"{package}.*")
        .should_not_import(
            *(p for other in forbidden(package) for p in (other, f"{other}.*"))
        )
        .check("app", only_direct_imports=True)
    )
