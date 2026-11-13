"""Unit tests for the ORM models' own behaviour."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from ipaddress import ip_network

import pytest

from app.models import Project, Visit
from app.models.auth import User, check_password_of_no_account, hash_api_token
from app.models.project import (
    candidate_patterns,
    is_trackable_hostname,
    normalize_hostname,
    parse_pattern,
    referrer_host,
)
from app.models.utils import parse_network_list
from app.models.visit import campaign_query, without_query

NOW = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)


def make_user() -> User:
    return User(username="u", email="u@example.com")


class TestApiToken:
    def test_only_the_hash_is_stored(self) -> None:
        user = make_user()

        token = user.generate_api_token()

        assert user.api_token_hash == hash_api_token(token)
        assert token not in (user.api_token_hash or "")

    def test_tokens_are_unique(self) -> None:
        user = make_user()

        assert user.generate_api_token() != user.generate_api_token()

    def test_expiry_honours_the_requested_lifetime(self) -> None:
        user = make_user()
        before = datetime.now(tz=UTC)

        user.generate_api_token(expires_in_days=30)

        assert user.api_token_expires_at is not None
        lifetime = user.api_token_expires_at - before
        assert timedelta(days=30) <= lifetime < timedelta(days=30, minutes=1)

    def test_revoke_clears_hash_and_expiry(self) -> None:
        user = make_user()
        user.generate_api_token()

        user.revoke_api_token()

        assert (user.api_token_hash, user.api_token_expires_at) == (None, None)


class TestEmailValidation:
    @pytest.mark.parametrize("bad", ["", "no-at-sign", "a@b", "@example.com"])
    def test_invalid_email_is_rejected(self, bad: str) -> None:
        with pytest.raises(ValueError, match="email"):
            User(username="u", email=bad)

    def test_valid_email_is_kept(self) -> None:
        assert User(username="u", email="a.b@example.org").email == "a.b@example.org"


def test_no_account_never_signs_in() -> None:
    """It checks a password all the same, against a hash nobody knows."""
    assert not check_password_of_no_account("")
    assert not check_password_of_no_account("admin123")


class TestVisit:
    def test_duration(self) -> None:
        visit = Visit(started_at=NOW, last_seen_at=NOW + timedelta(seconds=90))

        assert visit.duration == timedelta(seconds=90)


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("www.Google.com", "google.com"),
        ("example.com", ""),  # navigation within the site
        ("www.example.com", ""),
        ("", ""),
    ],
)
def test_referrer_host(host: str, expected: str) -> None:
    assert referrer_host(host, "example.com") == expected


class TestHostnames:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("Example.COM", "example.com"),
            ("www.example.com", "example.com"),
            ("example.com:8080", "example.com"),
            ("example.com.", "example.com"),
            ("[::1]:8080", "::1"),
            ("wwwx.example.com", "wwwx.example.com"),
        ],
    )
    def test_normalize(self, raw: str, expected: str) -> None:
        assert normalize_hostname(raw) == expected

    @pytest.mark.parametrize(
        ("host", "trackable"),
        [
            ("example.com", True),
            ("a.lab.example.com", True),
            ("localhost", False),
            ("app.localhost", False),
            ("printer.local", False),
            ("127.0.0.1", False),
            ("::1", False),
            ("bad host", False),
        ],
    )
    def test_trackable(self, host: str, trackable: bool) -> None:
        assert is_trackable_hostname(host) is trackable

    def test_candidates_most_specific_first(self) -> None:
        assert candidate_patterns("a.lab.example.com") == [
            "a.lab.example.com",
            "*.lab.example.com",
            "*.example.com",
            "*.com",
        ]

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            (" Example.com ", "example.com"),
            ("www.example.com", "example.com"),
            ("*.Lab.Example.com", "*.lab.example.com"),
            ("localhost", "localhost"),
        ],
    )
    def test_parse_pattern(self, raw: str, expected: str) -> None:
        assert parse_pattern(raw) == expected

    @pytest.mark.parametrize(
        "bad", ["", "*", "*.com", "a b.com", "*.*.example.com", "http://x.com"]
    )
    def test_invalid_pattern(self, bad: str) -> None:
        with pytest.raises(ValueError, match="Not a hostname"):
            parse_pattern(bad)


class TestBlockedCountries:
    def test_parsed_upper_cased(self) -> None:
        project = Project(name="p", blocked_countries="cn, ru,")

        assert project.get_blocked_countries() == {"CN", "RU"}


class TestIgnoredNetworks:
    def test_empty_list(self) -> None:
        assert parse_network_list("  ") == []

    def test_mixed_families_with_spacing(self) -> None:
        assert parse_network_list("10.0.0.0/8 , ::1/128") == [
            ip_network("10.0.0.0/8"),
            ip_network("::1/128"),
        ]

    def test_invalid_network_raises(self) -> None:
        with pytest.raises(ValueError, match="not-a-network"):
            parse_network_list("10.0.0.0/8, not-a-network")

    def test_project_reads_its_own_setting(self) -> None:
        project = Project(name="p", ignored_ips="192.168.0.0/16")

        assert project.get_ignored_networks() == [ip_network("192.168.0.0/16")]


@pytest.mark.parametrize(
    ("query", "kept"),
    [
        ("", ""),
        ("q=privacy&page=2", ""),
        (
            "utm_source=news&email=a%40b.c&utm_campaign=fall",
            "utm_source=news&utm_campaign=fall",
        ),
        ("utm_medium=", "utm_medium="),
        ("utm_source=mailer&utm_plz_email_id=68e8d2", "utm_source=mailer"),
    ],
)
def test_campaign_query(query: str, kept: str) -> None:
    assert campaign_query(query) == kept


@pytest.mark.parametrize(
    ("url", "kept"),
    [
        ("https://mail.example/inbox?id=42", "https://mail.example/inbox"),
        ("https://example.org/a#b", "https://example.org/a"),
        ("https://example.org/", "https://example.org/"),
    ],
)
def test_without_query(url: str, kept: str) -> None:
    assert without_query(url) == kept
