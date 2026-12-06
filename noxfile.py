"""Nox configuration."""

from __future__ import annotations

import nox

# Each Python the tests run on, as uv asks for it: uv finds it, or downloads
# it, whatever the machine has. NeoZen needs 3.12.4 or later, which a system's
# 3.12 may not be (Ubuntu 24.04 has 3.12.3). 3.15's betas don't load the
# `abi3t` wheels (argon2-cffi-bindings'), which the release does.
PYTHONS = {
    "3.12": ">=3.12.4,<3.13",
    "3.13": "3.13",
    "3.14": "3.14",
    "3.15": ">=3.15.0,<3.16",
}


@nox.session(venv_backend="none")
@nox.parametrize("version", list(PYTHONS))
def tests(session: nox.Session, version: str) -> None:
    """Run the test suite, in an environment of its own for each Python;
    pytest's arguments after `--` (nox -s tests -- -x tests/a_unit)."""
    session.run("make", "tracker", external=True)  # the app needs it
    session.run(
        "uv",
        "run",
        "--python",
        PYTHONS[version],
        "pytest",
        *session.posargs,
        external=True,
        env={"UV_PROJECT_ENVIRONMENT": f".nox/tests-{version}"},
    )


@nox.session
def check(session: nox.Session) -> None:
    """Run all checks (lint, typecheck, tests)."""
    session.run("make", "check", external=True)
