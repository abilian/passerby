"""The uvicorn import strings in hop3.toml and the Makefile must resolve.

A Procfile names its ASGI app as "module:attribute". Nothing imports that
string from Python, so removing or renaming the attribute breaks startup
without failing a single test.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
# Every file that starts the app. One that disappears fails the tests rather
# than dropping its check.
PROCFILES = ("hop3.toml", "Makefile")

# "uvicorn asgi:app --host ..." -> "asgi:app"
UVICORN_TARGET = re.compile(r"\buvicorn\s+([\w.]+:[\w.]+)")


def uvicorn_targets() -> list[tuple[str, str]]:
    """Every (procfile, import string) pair declared in the repository."""
    targets = []
    for name in PROCFILES:
        path = PROJECT_ROOT / name
        for match in UVICORN_TARGET.finditer(path.read_text()):
            targets.append((name, match.group(1)))
    return targets


def test_procfiles_declare_an_entrypoint() -> None:
    """Guard the guard: a typo in the regex must not silently pass."""
    assert uvicorn_targets(), "no uvicorn entrypoints found in the Procfiles"


@pytest.mark.parametrize(("procfile", "target"), uvicorn_targets())
def test_entrypoint_resolves(procfile: str, target: str) -> None:
    """The named module and attribute must import and exist."""
    module, _, attribute = target.partition(":")

    # A subprocess keeps the app construction out of this test session, and
    # supplies the settings a clean checkout would otherwise lack.
    env = {
        **os.environ,
        "DEBUG": "true",
        "SECRET_KEY": "entrypoint-check-only",
        "DATABASE_URL": "sqlite+aiosqlite:///:memory:",
    }
    # ken: S603 - the command is built from this repository's own Procfiles
    # and sys.executable, never from user input. A subprocess is what keeps
    # the app construction and its cached settings out of this test session.
    result = subprocess.run(  # noqa: S603
        [
            sys.executable,
            "-c",
            (
                f"import {module}; assert hasattr({module}, {attribute!r}), "
                f"'{target} has no attribute {attribute}'"
            ),
        ],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,  # the return code is the assertion below
    )

    assert result.returncode == 0, (
        f"{procfile} names '{target}', which does not import:\n{result.stderr}"
    )
