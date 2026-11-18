"""The migrations must build exactly the schema the models describe."""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import command

from app.config import get_settings
from app.db import alembic_config, upgrade_schemas

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def test_migrations_match_the_models(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fails when a model changed without a migration: run
    `alembic revision --autogenerate` then."""
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'db.sqlite3'}")
    monkeypatch.setenv("DEBUG", "true")
    get_settings.cache_clear()
    config = alembic_config()
    try:
        upgrade_schemas(get_settings().database_url)  # NeoZen's first: ours need them
        command.check(config)
        command.downgrade(config, "base")
    finally:
        get_settings.cache_clear()
