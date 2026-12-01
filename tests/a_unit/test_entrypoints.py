"""The layout that `abilian-analytics serve` runs must be one Myxo accepts.

Nothing else reads it before the app starts: a service renamed, an entry point
missing or a bad setting would break startup without failing a single test.
"""

from __future__ import annotations

import os
import subprocess
import sys
from typing import TYPE_CHECKING

from app.cli import LAYOUT

if TYPE_CHECKING:
    from pathlib import Path


def test_the_layout_checks_out(tmp_path: Path) -> None:
    """`myxo check` imports the layout's services (the web app, the jobs) and
    their schedules, and refuses a service no entry point declares."""
    # Nothing from the developer's shell: the layout reads HOST and PORT,
    # Myxo its own variables.
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(tmp_path),
        "DATABASE_URL": f"sqlite:///{tmp_path}/db.sqlite3",
    }
    # ken: S603 - the command is this interpreter and the package's own file,
    # never user input.
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "myxo", "check", str(LAYOUT)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,  # the output is the assertion below
    )
    assert result.stdout.strip() == f"{LAYOUT}: ok", result.stderr
