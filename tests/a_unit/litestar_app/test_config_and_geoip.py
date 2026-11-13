"""Configuration validation and GeoIP degradation."""

from __future__ import annotations

import secrets
from ipaddress import ip_address

import pytest
from loguru import logger

from app.litestar_app.config import MIN_SECRET_KEY_LENGTH, Settings
from app.litestar_app.services.geoip import GeoInfo, GeoIP


def settings_with(**kwargs: object) -> Settings:
    return Settings(
        _env_file=None, **{"DATABASE_URL": "sqlite+aiosqlite:///:memory:", **kwargs}
    )


class TestSecretKeyValidation:
    """Outside debug mode the secret must be a real random key."""

    @pytest.mark.parametrize(
        "secret",
        [
            "x",
            "a" * (MIN_SECRET_KEY_LENGTH - 1),
            "change-me-in-production-use-a-strong-random-key",
            "dev-key-that-is-long-enough-to-pass-length",
            "test-key-that-is-long-enough-to-pass-length",
        ],
    )
    def test_weak_secret_is_rejected_in_production(self, secret: str) -> None:
        with pytest.raises(ValueError, match="SECRET_KEY"):
            settings_with(DEBUG=False, SECRET_KEY=secret)

    def test_strong_secret_is_accepted(self) -> None:
        secret = secrets.token_urlsafe(32)

        assert settings_with(DEBUG=False, SECRET_KEY=secret).secret_key == secret

    def test_debug_mode_allows_weak_secrets(self) -> None:
        """Local development must not need a production-grade key."""
        assert settings_with(DEBUG=True, SECRET_KEY="x").secret_key == "x"


class TestGeoIPDegradation:
    """A missing database degrades quietly, and only complains once."""

    def test_lookup_returns_empty_without_databases(self) -> None:
        geoip = GeoIP(
            settings_with(
                DEBUG=True,
                SECRET_KEY="x",
                GEOIP_DIR="/nonexistent",
            )
        )

        assert geoip.lookup(ip_address("8.8.8.8")) == GeoInfo()

    def test_missing_database_warns_once_not_per_lookup(self) -> None:
        """Retrying per lookup would log twice on every analytics hit."""
        geoip = GeoIP(
            settings_with(
                DEBUG=True,
                SECRET_KEY="x",
                GEOIP_DIR="/nonexistent",
            )
        )
        warnings: list[str] = []
        sink_id = logger.add(warnings.append, level="WARNING")

        try:
            for _ in range(5):
                geoip.lookup(ip_address("8.8.8.8"))
        finally:
            logger.remove(sink_id)

        # One warning per database, however many lookups are attempted.
        assert len(warnings) == 2
