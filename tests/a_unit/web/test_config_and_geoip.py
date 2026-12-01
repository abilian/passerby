"""Configuration validation and GeoIP degradation."""

from __future__ import annotations

import secrets
from ipaddress import ip_address
from typing import Any

import pytest

from passerby.config import MIN_SECRET_KEY_LENGTH, Settings
from passerby.tracking.geoip import GeoInfo, GeoIP


def settings_with(**kwargs: Any) -> Settings:
    values: dict[str, Any] = {"DATABASE_URL": "sqlite+aiosqlite:///:memory:", **kwargs}
    return Settings(**values)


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

    def test_a_missing_secret_is_named(self) -> None:
        """Not taken for a placeholder that nobody wrote."""
        with pytest.raises(ValueError, match="SECRET_KEY is required"):
            settings_with(DEBUG=False)

    def test_strong_secret_is_accepted(self) -> None:
        secret = secrets.token_urlsafe(32)

        assert settings_with(DEBUG=False, SECRET_KEY=secret).secret_key == secret

    def test_debug_mode_allows_weak_secrets(self) -> None:
        """Local development must not need a production-grade key."""
        assert settings_with(DEBUG=True, SECRET_KEY="x").secret_key == "x"


class TestIdentityProvider:
    """A provider half configured fails at the start, not at a sign-in."""

    PROVIDER = {
        "DEBUG": True,
        "OIDC_ISSUER": "https://login.example.org",
        "OIDC_CLIENT_ID": "analytics",
        "OIDC_CLIENT_SECRET": "secret",
        "PUBLIC_URL": "https://stats.example.com",
    }

    @pytest.mark.parametrize(
        "name", ["OIDC_CLIENT_ID", "OIDC_CLIENT_SECRET", "PUBLIC_URL"]
    )
    def test_a_missing_setting_is_named(self, name: str) -> None:
        with pytest.raises(ValueError, match=f"set {name} too"):
            settings_with(**{**self.PROVIDER, name: ""})

    def test_none_is_needed_without_an_issuer(self) -> None:
        assert settings_with(DEBUG=True).oidc_domains == frozenset()

    def test_the_allowed_domains(self) -> None:
        settings = settings_with(
            **self.PROVIDER, OIDC_ALLOWED_DOMAINS="Example.com, example.net,\n"
        )

        assert settings.oidc_domains == {"example.com", "example.net"}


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

    def test_missing_database_warns_once_not_per_lookup(self, caplog) -> None:
        """Retrying per lookup would log twice on every analytics hit."""
        geoip = GeoIP(
            settings_with(
                DEBUG=True,
                SECRET_KEY="x",
                GEOIP_DIR="/nonexistent",
            )
        )
        for _ in range(5):
            geoip.lookup(ip_address("8.8.8.8"))

        # One warning per database, however many lookups are attempted.
        assert [r.levelname for r in caplog.records] == ["WARNING", "WARNING"]
