"""Configuration and fixtures for unit tests.

Unit tests should:
- Run fast (no I/O, no network)
- Be isolated (no external dependencies)
- Test single units of code
- Use stubs/fakes instead of mocks where possible
"""

from __future__ import annotations

import pytest

from app.litestar_app.auth.session import SessionManager
from app.litestar_app.config import Settings


class UnitTestSettings(Settings):
    """Settings for unit tests - minimal configuration."""

    database_url: str = "sqlite:///:memory:"
    debug: bool = True
    secret_key: str = "unit-test-secret-key"


@pytest.fixture
def test_settings() -> Settings:
    """Provide test settings for unit tests."""
    return UnitTestSettings(_env_file=None)


@pytest.fixture
def session_manager(test_settings: Settings) -> SessionManager:
    """Provide a session manager keyed by the unit test settings."""
    return SessionManager(test_settings)
