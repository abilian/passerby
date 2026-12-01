"""Configuration and fixtures for unit tests.

Unit tests should:
- Run fast (no I/O, no network)
- Be isolated (no external dependencies)
- Test single units of code
- Use stubs/fakes instead of mocks where possible
"""

from __future__ import annotations

import pytest

from passerby.config import Settings


@pytest.fixture
def test_settings() -> Settings:
    """Provide test settings for unit tests."""
    return Settings(
        DATABASE_URL="sqlite:///:memory:",
        DEBUG=True,
        SECRET_KEY="unit-test-secret-key",
    )
