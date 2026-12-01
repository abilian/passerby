"""DB-IP's databases: downloaded monthly, reloaded by the app when they
change. No network: a mock transport stands for db-ip.com, and a fake
reader for real databases."""

from __future__ import annotations

import gzip
import os
from datetime import date, timedelta
from ipaddress import ip_address
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from passerby.tracking import geoip as geoip_module
from passerby.tracking.geoip import (
    GeoIP,
    GeoIPUpdateError,
    database_path,
    needs_update,
    update_database,
)

pytestmark = pytest.mark.anyio

TODAY = date(2026, 11, 2)


class FakeReader:
    """Reads a "database" whose content is the country it answers."""

    opened: list[str] = []

    def __init__(self, path: str) -> None:
        self.country_code = Path(path).read_bytes().decode()
        if self.country_code == "broken":
            msg = "not a database"
            raise ValueError(msg)
        FakeReader.opened.append(self.country_code)

    def country(self, ip: str) -> SimpleNamespace:
        return SimpleNamespace(country=SimpleNamespace(iso_code=self.country_code))

    def close(self) -> None:
        pass


@pytest.fixture(autouse=True)
def fake_reader(monkeypatch) -> None:
    FakeReader.opened = []
    monkeypatch.setattr(geoip_module.geoip2.database, "Reader", FakeReader)


def dbip(files: dict[str, bytes]) -> httpx.AsyncClient:
    """db-ip.com serving `files` (by month and kind), gzipped; 404 otherwise."""

    def answer(request: httpx.Request) -> httpx.Response:
        name = request.url.path.rsplit("/", 1)[-1]
        if name in files:
            return httpx.Response(200, content=gzip.compress(files[name]))
        return httpx.Response(404)

    return httpx.AsyncClient(transport=httpx.MockTransport(answer))


async def test_download_this_months_database(tmp_path) -> None:
    client = dbip({"dbip-country-lite-2026-11.mmdb.gz": b"FR"})

    url = await update_database(client, tmp_path, "country", TODAY)

    assert url.endswith("dbip-country-lite-2026-11.mmdb.gz")
    assert database_path(tmp_path, "country").read_bytes() == b"FR"


async def test_last_months_until_this_months_is_out(tmp_path) -> None:
    client = dbip({"dbip-asn-lite-2026-10.mmdb.gz": b"DE"})

    url = await update_database(client, tmp_path, "asn", TODAY)

    assert url.endswith("2026-10.mmdb.gz")


async def test_a_broken_download_leaves_the_database_in_place(tmp_path) -> None:
    database_path(tmp_path, "country").write_bytes(b"FR")
    client = dbip({"dbip-country-lite-2026-11.mmdb.gz": b"broken"})

    with pytest.raises(GeoIPUpdateError, match="not a readable database"):
        await update_database(client, tmp_path, "country", TODAY)

    assert database_path(tmp_path, "country").read_bytes() == b"FR"
    assert list(tmp_path.iterdir()) == [database_path(tmp_path, "country")]


async def test_nothing_to_download(tmp_path) -> None:
    with pytest.raises(GeoIPUpdateError, match="2026-11 or 2026-10"):
        await update_database(dbip({}), tmp_path, "country", TODAY)


def test_the_app_reloads_a_database_that_changed(tmp_path, test_settings) -> None:
    geoip = GeoIP(test_settings.model_copy(update={"geoip_dir": str(tmp_path)}))
    path = database_path(tmp_path, "country")

    before = geoip.lookup(ip_address("192.0.2.1")).country  # no file yet
    path.write_bytes(b"FR")
    first = geoip.lookup(ip_address("192.0.2.1")).country
    again = geoip.lookup(ip_address("192.0.2.1")).country
    path.write_bytes(b"DE")
    later = path.stat().st_mtime_ns + 1_000_000_000  # a later modification
    os.utime(path, ns=(later, later))
    updated = geoip.lookup(ip_address("192.0.2.1")).country

    assert (before, first, again, updated) == ("", "FR", "FR", "DE")
    assert FakeReader.opened == ["FR", "DE"]  # opened once per version


def test_needs_update(tmp_path) -> None:
    path = database_path(tmp_path, "asn")
    week = timedelta(days=7)

    assert needs_update(tmp_path, "asn", week)  # missing
    path.write_bytes(b"x")
    assert not needs_update(tmp_path, "asn", week)
    old = path.stat().st_mtime - 8 * 86400
    os.utime(path, (old, old))
    assert needs_update(tmp_path, "asn", week)
