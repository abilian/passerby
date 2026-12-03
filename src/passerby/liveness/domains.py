"""When the domain names of the watched sites expire, as their registries
say through RDAP (RFC 9083): plain HTTPS and JSON, asked of the registry of
each top-level domain, which IANA's bootstrap file names. Run daily by the
worker; nothing but the domain names leaves the server."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import httpx

from passerby.liveness.checks import monitored_sites

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)

# The registries' RDAP servers, by top-level domain (RFC 9224).
BOOTSTRAP = "https://data.iana.org/rdap/dns.json"


def servers(bootstrap: dict[str, Any]) -> dict[str, str]:
    """Each top-level domain's RDAP server, from IANA's bootstrap file."""
    return {
        tld: urls[0] for tlds, urls in bootstrap["services"] for tld in tlds if urls
    }


def expiration(answer: dict[str, Any]) -> datetime | None:
    """When a domain expires, as its registry's answer says; None if it
    doesn't say (some registries don't)."""
    for event in answer.get("events", []):
        if event.get("eventAction") == "expiration":
            date = datetime.fromisoformat(event["eventDate"])
            return date if date.tzinfo else date.replace(tzinfo=UTC)  # as UTC
    return None


def candidates(hostname: str) -> list[str]:
    """The names a hostname may be registered as, the longest first: the
    first a registry knows is the registered one (www.shop.example.co.uk:
    shop.example.co.uk is a subdomain, unknown; example.co.uk is it)."""
    labels = hostname.split(".")
    return [".".join(labels[i:]) for i in range(len(labels) - 1)]


async def domain_expiry(
    client: httpx.AsyncClient, hostname: str, rdap: dict[str, str]
) -> datetime | None:
    """When the domain a hostname is under expires; None when no registry
    says (an address, a top-level domain without RDAP, no expiration
    given). HTTPError if a registry can't be asked."""
    server = rdap.get(hostname.rsplit(".", 1)[-1])
    if server is None:
        return None
    for name in candidates(hostname):
        response = await client.get(f"{server.rstrip('/')}/domain/{name}")
        if response.status_code == httpx.codes.NOT_FOUND:
            continue
        response.raise_for_status()
        return expiration(response.json())
    return None


async def check_domains(db: AsyncSession, client: httpx.AsyncClient) -> None:
    """Record when the domain of each watched site expires. A registry that
    can't be asked leaves the site's as it was: it is asked again the next
    day."""
    rdap = servers((await client.get(BOOTSTRAP)).raise_for_status().json())
    found: dict[str, datetime | None] = {}
    for site in await db.scalars(monitored_sites()):
        if site.hostname not in found:
            try:
                found[site.hostname] = await domain_expiry(client, site.hostname, rdap)
            except (httpx.HTTPError, ValueError) as e:  # ValueError: not JSON, a date
                log.warning("RDAP for %s failed: %s", site.hostname, e)
                continue
        site.domain_expires_at = found[site.hostname]
