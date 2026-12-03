"""Reading IANA's bootstrap file and a registry's RDAP answer."""

from __future__ import annotations

from datetime import UTC, datetime

from passerby.liveness.domains import candidates, expiration, servers


def test_each_tld_gets_its_registrys_first_server() -> None:
    bootstrap = {
        "services": [
            [["com", "net"], ["https://rdap.verisign.example/", "http://x/"]],
            [["fr"], ["https://rdap.nic.example/"]],
            [["none"], []],
        ]
    }

    assert servers(bootstrap) == {
        "com": "https://rdap.verisign.example/",
        "net": "https://rdap.verisign.example/",
        "fr": "https://rdap.nic.example/",
    }


def test_the_expiration_event_in_utc() -> None:
    zoned = {
        "events": [
            {"eventAction": "expiration", "eventDate": "2027-01-02T03:04:05+01:00"}
        ]
    }
    plain = {
        "events": [{"eventAction": "expiration", "eventDate": "2027-01-02T03:04:05"}]
    }

    assert expiration(zoned) == datetime(2027, 1, 2, 2, 4, 5, tzinfo=UTC)
    assert expiration(plain) == datetime(2027, 1, 2, 3, 4, 5, tzinfo=UTC)
    assert (
        expiration(
            {"events": [{"eventAction": "registration", "eventDate": "2001-01-01"}]}
        )
        is None
    )
    assert expiration({}) is None


def test_the_names_to_ask_longest_first() -> None:
    assert candidates("www.shop.example.co.uk") == [
        "www.shop.example.co.uk",
        "shop.example.co.uk",
        "example.co.uk",
        "co.uk",
    ]
    assert candidates("example.com") == ["example.com"]
