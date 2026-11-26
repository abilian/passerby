"""Where a visit comes from: its country and its network (autonomous system).

From DB-IP's free "Lite" databases (CC BY 4.0: the pages that show their data
credit DB-IP), which `abilian-analytics geoip update` downloads into the
GEOIP_DIR directory each month. The app reopens a database when the file
changes, so an update needs no restart.
"""

from __future__ import annotations

import gzip
import logging
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol

import geoip2.database
from geoip2.errors import AddressNotFoundError
from maxminddb.errors import InvalidDatabaseError

from app.db import utcnow

if TYPE_CHECKING:
    from ipaddress import IPv4Address, IPv6Address

    import httpx

    from app.config import Settings

log = logging.getLogger(__name__)

Kind = Literal["country", "asn"]
KINDS: tuple[Kind, ...] = ("country", "asn")
# Published at the start of each month; the previous month's stays online.
DBIP_URL = "https://download.db-ip.com/free/dbip-{kind}-lite-{month}.mmdb.gz"


class GeoIPUpdateError(Exception):
    """A database couldn't be downloaded; the message says why."""


@dataclass(frozen=True)
class GeoInfo:
    country: str = ""
    asn: int | None = None
    asn_org: str = ""


class Locator(Protocol):
    """What ingest asks of an address: its country and its network."""

    def lookup(self, ip: IPv4Address | IPv6Address) -> GeoInfo: ...


def database_path(directory: str | Path, kind: Kind) -> Path:
    return Path(directory) / f"{kind}.mmdb"


class GeoIP:
    """Looks addresses up in the country and ASN databases.

    Each database is opened on first use, and again when its file changes
    (a monthly update) or appears. A missing file is logged once, not on
    every hit; lookups then leave the field empty.
    """

    def __init__(self, settings: Settings) -> None:
        self._directory = settings.geoip_dir
        # Per database: the file's modification time when opened, and the
        # reader (None while the file is missing).
        self._readers: dict[Kind, tuple[int | None, geoip2.database.Reader | None]] = {}

    def lookup(self, ip: IPv4Address | IPv6Address) -> GeoInfo:
        """Country and autonomous system of an IP address.

        Each database answers independently: a missing ASN database still
        leaves the country, and vice versa. Unknown fields stay empty.
        """
        country, asn, asn_org = "", None, ""
        # Unknown addresses have no data; that's not an error.
        if (reader := self._reader("country")) is not None:
            with suppress(AddressNotFoundError):
                country = reader.country(ip).country.iso_code or ""
        if (reader := self._reader("asn")) is not None:
            with suppress(AddressNotFoundError):
                result = reader.asn(ip)
                asn = result.autonomous_system_number
                asn_org = result.autonomous_system_organization or ""
        return GeoInfo(country=country, asn=asn, asn_org=asn_org)

    def _reader(self, kind: Kind) -> geoip2.database.Reader | None:
        """The database's reader, reopened if its file changed since."""
        path = database_path(self._directory, kind)
        try:
            modified: int | None = path.stat().st_mtime_ns
        except FileNotFoundError:
            modified = None
        if kind in self._readers and self._readers[kind][0] == modified:
            return self._readers[kind][1]

        if kind in self._readers and (old := self._readers[kind][1]) is not None:
            old.close()
        reader = None
        if modified is None:
            log.warning(
                "No GeoIP %s database at %s: visits get no %s until "
                "`abilian-analytics geoip update` downloads it.",
                kind,
                path,
                kind,
            )
        else:
            try:
                reader = geoip2.database.Reader(str(path))
            except (OSError, ValueError, InvalidDatabaseError) as e:
                log.warning("Can't open %s: %s", path, e)
        self._readers[kind] = (modified, reader)
        return reader

    def built(self, kind: Kind) -> datetime | None:
        """When the database was built, or None if there is none."""
        reader = self._reader(kind)
        if reader is None:
            return None
        return datetime.fromtimestamp(reader.metadata().build_epoch, tz=UTC)

    def close(self) -> None:
        """Close the database readers."""
        for _, reader in self._readers.values():
            if reader is not None:
                reader.close()
        self._readers.clear()


async def update_database(
    client: httpx.AsyncClient, directory: str | Path, kind: Kind, today: date
) -> str:
    """Download this month's database (last month's, early in a month when
    the new one isn't out yet), check that it opens, and put it in place in
    one step, so the app never reads half a file. Returns the URL used."""
    first = today.replace(day=1)
    months = [first, (first - timedelta(days=1)).replace(day=1)]
    target = database_path(directory, kind)
    target.parent.mkdir(parents=True, exist_ok=True)
    for month in months:
        url = DBIP_URL.format(kind=kind, month=f"{month:%Y-%m}")
        response = await client.get(url)
        if response.status_code == 404:
            continue
        response.raise_for_status()
        partial = target.with_suffix(".partial")
        try:
            partial.write_bytes(gzip.decompress(response.content))
            geoip2.database.Reader(str(partial)).close()  # a database, whole
        except (OSError, ValueError, InvalidDatabaseError) as e:
            partial.unlink(missing_ok=True)
            msg = f"{url} is not a readable database: {e}"
            raise GeoIPUpdateError(msg) from e
        partial.replace(target)
        return url
    msg = f"No {kind} database at db-ip.com for {months[0]:%Y-%m} or {months[1]:%Y-%m}"
    raise GeoIPUpdateError(msg)


def needs_update(directory: str | Path, kind: Kind, max_age: timedelta) -> bool:
    """The database is missing, or its file is older than `max_age`."""
    path = database_path(directory, kind)
    if not path.exists():
        return True
    modified = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
    return utcnow() - modified > max_age
