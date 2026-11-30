"""What starts the app must name a layout that Myxo accepts.

hop3.toml, the Makefile and the demo's hop3.toml start the app with
`myxo serve LAYOUT`, the layout's path relative to their directory. Nothing
imports the layout from Python: a service renamed, an entry point missing or
a bad setting would break startup without failing a single test.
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
PROCFILES = ("hop3.toml", "Makefile", "demo/hop3.toml")

# "myxo serve layout.toml" -> "layout.toml"
MYXO_LAYOUT = re.compile(r"\bmyxo serve\s+([\w./-]+\.toml)")


def layouts() -> list[tuple[str, str]]:
    """Every (procfile, layout) pair declared in the repository."""
    return [
        (name, match.group(1))
        for name in PROCFILES
        for match in MYXO_LAYOUT.finditer((PROJECT_ROOT / name).read_text())
    ]


def test_procfiles_start_the_app() -> None:
    """Guard the guard: a typo in the regex must not silently pass."""
    assert {name for name, _ in layouts()} == set(PROCFILES)


@pytest.mark.parametrize(("procfile", "layout"), layouts())
def test_the_layout_checks_out(procfile: str, layout: str, tmp_path: Path) -> None:
    """`myxo check` imports the layout's services (the web app, the jobs) and
    their schedules, and refuses a service no entry point declares."""
    # Nothing from the developer's shell: the layout reads HOST and PORT,
    # Myxo its own variables.
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(tmp_path),
        "DATABASE_URL": f"sqlite:///{tmp_path}/db.sqlite3",
    }
    # ken: S603 - the command is built from this repository's own Procfiles
    # and sys.executable, never from user input.
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "myxo", "check", layout],
        cwd=(PROJECT_ROOT / procfile).parent,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,  # the output is the assertion below
    )
    assert result.stdout.strip() == f"{layout}: ok", (
        f"{procfile} serves {layout}, which Myxo refuses:\n{result.stderr}"
    )
