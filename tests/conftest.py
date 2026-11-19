"""Shared pytest fixtures and configuration.

Test Pyramid Structure:
- tests/a_unit/        - Unit tests (fast, isolated, no I/O)
- tests/b_integration/ - Integration tests (component interactions, file I/O)
- tests/c_e2e/         - End-to-end tests (full app/CLI workflows)

Run specific test types:
    uv run pytest -m unit              # Run only unit tests
    uv run pytest -m integration       # Run only integration tests
    uv run pytest -m e2e               # Run only e2e tests
    uv run pytest tests/a_unit/        # Run by directory
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.config import Settings

# The suite reads nothing of the developer's machine: no setting from the
# shell (direnv exports DEBUG and DATABASE_URL here), and no .env file (which
# holds a SECRET_KEY). Either would pass a test that fails on a build machine.
# Tests choose their database with TEST_DATABASE_URL, and set what else they
# need themselves.
SETTINGS_FROM_ENVIRONMENT = sorted(
    field.alias for field in Settings.model_fields.values() if field.alias
)
for name in SETTINGS_FROM_ENVIRONMENT:
    os.environ.pop(name, None)
Settings.model_config["env_file"] = None


def pytest_collection_modifyitems(config, items):
    """Automatically apply markers based on test directory."""
    for item in items:
        # Get the path relative to tests/
        test_path = Path(item.fspath)
        parts = test_path.parts

        # Apply markers based on directory
        if "a_unit" in parts:
            item.add_marker(pytest.mark.unit)
        elif "b_integration" in parts:
            item.add_marker(pytest.mark.integration)
        elif "c_e2e" in parts:
            item.add_marker(pytest.mark.e2e)


# -----------------------------------------------------------------------------
# Shared Fixtures
# -----------------------------------------------------------------------------


@pytest.fixture
def anyio_backend() -> str:
    """Run anyio tests on asyncio; trio is not a dependency of this project."""
    return "asyncio"
