"""Litestar application configuration using Pydantic Settings."""

from __future__ import annotations

import re
from datetime import timedelta
from functools import lru_cache

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Substrings that mark a secret as a placeholder rather than a real key.
INSECURE_SECRET_PATTERNS = ("change-me", "changeme", "secret-key", "dev-", "test-")
MIN_SECRET_KEY_LENGTH = 32

# Page size policy, shared by the HTML views and the JSON API.
MAX_PAGE_SIZE = 1000
DEFAULT_PAGE_SIZE = 100


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_prefix="",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Required, with no default: without it the app would run on a SQLite
    # file inside the deployed tree, which the next deploy replaces.
    database_url: str = Field(alias="DATABASE_URL")

    # A visit ends after this much inactivity.
    visit_timeout_minutes: int = Field(default=30, alias="VISIT_TIMEOUT_MINUTES")

    # Visits left out of the reports are deleted after this many days.
    excluded_retention_days: int = Field(default=30, alias="EXCLUDED_RETENTION_DAYS")

    # Where `abilian-analytics geoip update` keeps DB-IP's databases, and the
    # app reads them: country.mmdb and asn.mmdb.
    geoip_dir: str = Field(default="data/geoip", alias="GEOIP_DIR")

    # The app's address as its users reach it (https://stats.example.com), for
    # the links in what it sends: alerts, emails. Without it, they have none.
    public_url: str = Field(default="", alias="PUBLIC_URL")

    # A demo instance: the jobs add made-up visits to the projects that
    # `abilian-analytics demo seed` made, a few a minute (app.demo).
    demo: bool = Field(default=False, alias="DEMO")

    # Where the worker sends mail (alerts, reports): an SMTP server without
    # authentication, as Hop3's email addon injects it (127.0.0.1:25, its
    # relay). Without SMTP_HOST, the app sends no mail and offers none.
    smtp_host: str = Field(default="", alias="SMTP_HOST")
    smtp_port: int = Field(default=25, alias="SMTP_PORT")
    smtp_from: str = Field(default="", alias="SMTP_FROM")

    # Signing in through an identity provider (OpenID Connect), beside the
    # passwords: its issuer, exactly as its discovery document names it, and
    # what it knows the app as. Without OIDC_ISSUER, there is none.
    oidc_issuer: str = Field(default="", alias="OIDC_ISSUER")
    oidc_client_id: str = Field(default="", alias="OIDC_CLIENT_ID")
    oidc_client_secret: str = Field(default="", alias="OIDC_CLIENT_SECRET")
    # What the pages call it: "Sign in with …".
    oidc_name: str = Field(default="your organization", alias="OIDC_NAME")
    # The domains whose addresses, once verified by the provider, open the
    # account with that email, or a new one. Without any, the provider signs
    # in linked accounts only.
    oidc_allowed_domains: str = Field(default="", alias="OIDC_ALLOWED_DOMAINS")
    # For a provider that verifies every address, and doesn't say so.
    oidc_trust_email: bool = Field(default=False, alias="OIDC_TRUST_EMAIL")

    # Server settings
    debug: bool = Field(default=False, alias="DEBUG")

    # Authentication settings
    secret_key: str = Field(
        default="change-me-in-production-use-a-strong-random-key",
        alias="SECRET_KEY",
    )
    auth_session_timeout: int = Field(
        default=86400,  # 24 hours
        alias="AUTH_SESSION_TIMEOUT",
    )
    auth_cookie_name: str = Field(
        default="aa_session",  # Unique name to avoid conflicts with old cookies
        alias="AUTH_COOKIE_NAME",
    )

    @property
    def sends_mail(self) -> bool:
        return bool(self.smtp_host and self.smtp_from)

    @property
    def oidc_domains(self) -> frozenset[str]:
        """The allowed domains, which the setting separates by commas or
        spaces."""
        return frozenset(re.split(r"[,\s]+", self.oidc_allowed_domains.lower())) - {""}

    @model_validator(mode="after")
    def validate_identity_provider(self) -> Settings:
        """A provider needs all its settings, and the app's own address, to
        which it sends people back: refuse to start rather than to sign in."""
        needed = {
            "OIDC_CLIENT_ID": self.oidc_client_id,
            "OIDC_CLIENT_SECRET": self.oidc_client_secret,
            "PUBLIC_URL": self.public_url,
        }
        missing = [name for name, value in needed.items() if not value]
        if self.oidc_issuer and missing:
            msg = f"OIDC_ISSUER is set: set {', '.join(missing)} too."
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def validate_production_settings(self) -> Settings:
        """Reject weak secrets outside debug mode.

        The secret keys the session cipher and its signatures, so a short
        or placeholder value undermines every session cookie we issue.
        """
        if self.debug:
            return self

        hint = (
            " Generate one with: "
            "python -c 'import secrets; print(secrets.token_urlsafe(32))'"
        )
        if "secret_key" not in self.model_fields_set:
            raise ValueError("SECRET_KEY is required." + hint)
        lowered = self.secret_key.lower()
        for pattern in INSECURE_SECRET_PATTERNS:
            if pattern in lowered:
                msg = (
                    f"SECRET_KEY contains {pattern!r} and looks like a placeholder."
                    + hint
                )
                raise ValueError(msg)

        if len(self.secret_key) < MIN_SECRET_KEY_LENGTH:
            msg = (
                f"SECRET_KEY must be at least {MIN_SECRET_KEY_LENGTH} characters, "
                f"got {len(self.secret_key)}." + hint
            )
            raise ValueError(msg)

        return self

    @property
    def async_database_url(self) -> str:
        """Convert sync database URI to async if needed."""
        uri = self.database_url
        if uri.startswith("sqlite:///"):
            return uri.replace("sqlite:///", "sqlite+aiosqlite:///")
        if uri.startswith("postgresql://"):
            return uri.replace("postgresql://", "postgresql+asyncpg://")
        return uri

    @property
    def visit_timeout(self) -> timedelta:
        return timedelta(minutes=self.visit_timeout_minutes)


@lru_cache
def get_settings() -> Settings:
    """Get cached settings instance."""
    # ken: call-arg - pydantic-settings reads DATABASE_URL from the
    # environment; mypy and zuban only see a required constructor argument.
    return Settings()  # type: ignore[call-arg]
