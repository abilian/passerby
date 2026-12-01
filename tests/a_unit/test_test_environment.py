"""The suite reads no setting of the developer's machine: abilian-devtools'
pytest plugin, configured by `settings_class` in pyproject.toml, removes the
variables the settings read and turns off their .env file."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from abilian_devtools.pytest_plugin import environment_names

from passerby.config import Settings

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def test_no_setting_comes_from_the_shell() -> None:
    names = set(environment_names(Settings))

    assert {"DATABASE_URL", "DEBUG", "SECRET_KEY"} <= names
    assert not names & {name.upper() for name in os.environ}


def test_no_setting_comes_from_a_dotenv_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text("SECRET_KEY=from-the-developers-dotenv-file\n")
    monkeypatch.chdir(tmp_path)

    settings = Settings(DATABASE_URL="sqlite://", DEBUG=True)

    assert settings.secret_key != "from-the-developers-dotenv-file"
