"""The suite's own guard: tests read no setting of the developer's machine
(tests/conftest.py)."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from app.config import Settings
from tests.conftest import SETTINGS_FROM_ENVIRONMENT

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def test_no_setting_comes_from_the_shell() -> None:
    assert {"DATABASE_URL", "DEBUG", "SECRET_KEY"} <= set(SETTINGS_FROM_ENVIRONMENT)
    assert not set(SETTINGS_FROM_ENVIRONMENT) & set(os.environ)


def test_no_setting_comes_from_a_dotenv_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text("SECRET_KEY=from-the-developers-dotenv-file\n")
    monkeypatch.chdir(tmp_path)

    settings = Settings(DATABASE_URL="sqlite://", DEBUG=True)

    assert settings.secret_key != "from-the-developers-dotenv-file"
