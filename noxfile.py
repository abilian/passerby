"""Nox configuration."""

from __future__ import annotations

import nox

PYTHONS = ["3.12", "3.13", "3.14"]


@nox.session(python=PYTHONS)
def tests(session: nox.Session):
    """Run the test suite."""
    session.env["UV_PYTHON"] = session.python
    session.run("make", "test", external=True)


@nox.session
def check(session: nox.Session):
    """Run all checks (lint, typecheck, tests)."""
    session.run("make", "check", external=True)
