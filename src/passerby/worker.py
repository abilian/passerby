"""The background jobs, each on its schedule: a Myxo service (`jobs`) that
runs in the app's own process, beside the web app (`layout.toml`).

Myxo runs each schedule from one process of the installation, at most once
per period, and the first period's run when the process starts. A run that
fails is logged, and the next period runs as usual: one job's trouble (a site
down, a mail server away, db-ip.com unreachable) leaves the others be.
"""

from __future__ import annotations

import logging
import random
import sys
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import TYPE_CHECKING

import httpx
from myxo import Service
from myxo.schedule import scheduled
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from passerby.alerts.reports import send_reports
from passerby.alerts.send import Sender, incident_alert, send_alerts, send_incidents
from passerby.config import get_settings
from passerby.db import utcnow
from passerby.demo.traffic import announcement, tick
from passerby.housekeeping.retention import purge
from passerby.liveness.checks import (
    CHECK_EVERY,
    TIMEOUT as LIVENESS_TIMEOUT,
    check_sites,
)
from passerby.liveness.domains import check_domains
from passerby.net import PublicOnly
from passerby.reporting.stats import AsyncStatsService
from passerby.tracking.geoip import (
    KINDS,
    GeoIPUpdateError,
    Kind,
    needs_update,
    update_database,
)

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable

log = logging.getLogger(__name__)


def quiet_libraries() -> None:
    """Leave out of the log what goes well in the libraries, at INFO: httpx
    logs every request it makes (each site check, each redirect), Alembic
    each reading of the schema's version (the health checks)."""
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("alembic").setLevel(logging.WARNING)


# Data past its retention period, and what expired, deleted daily.
HOUSEKEEPING_EVERY = timedelta(days=1)
# GeoIP: checked daily, and a file downloaded again after a week, so that a
# new monthly release from DB-IP arrives within a week. A failed download
# leaves the databases in place, and is tried again the next day.
GEOIP_EVERY = timedelta(days=1)
GEOIP_MAX_AGE = timedelta(days=7)
# The bell's rules are checked this often; a problem is posted when it appears.
ALERTS_EVERY = timedelta(minutes=5)
# Reports due are looked for this often; they go out from 7:00, local time.
REPORTS_EVERY = timedelta(minutes=15)
# A demo instance gets its made-up visits this often (DEMO); the first
# time, its projects and their history.
DEMO_EVERY = timedelta(minutes=1)
# What a webhook gets to answer.
WEBHOOK_TIMEOUT = 10
# Domain names expire in months: asked of their registries daily.
DOMAINS_EVERY = timedelta(days=1)
UP_TO_DATE = "up to date"


async def update_geoip(max_age: timedelta | None) -> list[tuple[Kind, str]]:
    """Download DB-IP's databases (only stale ones, with `max_age`); for each
    kind, where it came from, or "up to date". The web app reloads them."""
    directory = get_settings().geoip_dir
    done: list[tuple[Kind, str]] = []
    async with httpx.AsyncClient(
        timeout=60, follow_redirects=True, headers={"user-agent": "Passerby"}
    ) as client:
        for kind in KINDS:
            if max_age is not None and not needs_update(directory, kind, max_age):
                done.append((kind, UP_TO_DATE))
                continue
            try:
                url = await update_database(client, directory, kind, utcnow().date())
            except httpx.HTTPError as e:
                msg = f"{kind}: {e}"
                raise GeoIPUpdateError(msg) from e
            done.append((kind, url))
    return done


@asynccontextmanager
async def transaction() -> AsyncGenerator[AsyncSession]:
    """A session for one run of a job, committed if the run succeeds; the
    job may commit on the way, and keeps reading what it loaded."""
    engine = create_async_engine(get_settings().async_database_url)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            yield session
            await session.commit()
    finally:
        await engine.dispose()


class Worker(Service):
    """The jobs. Each answers for its own failures through Myxo's log."""

    name = "jobs"
    # On a demo instance: its links are printed, on the demo job's first run
    # in this process, after the lines of the start.
    announced = False

    async def run(self, ready: Callable[[], None]) -> None:
        quiet_libraries()
        await super().run(ready)

    @scheduled(every=HOUSEKEEPING_EVERY)
    async def housekeeping(self) -> None:
        now = utcnow()
        async with transaction() as session:
            purged = await purge(session, now, get_settings().excluded_retention_days)
        log.info(
            "purged %d visits, %d events, %d unclaimed hostnames",
            purged.visits,
            purged.events,
            purged.unclaimed_hosts,
        )

    @scheduled(every=GEOIP_EVERY)
    async def geoip(self) -> None:
        for kind, source in await update_geoip(GEOIP_MAX_AGE):
            level = logging.DEBUG if source == UP_TO_DATE else logging.INFO
            log.log(level, "geoip %s: %s", kind, source)

    @scheduled(every=ALERTS_EVERY)
    async def alerts(self) -> None:
        now = utcnow()
        async with (
            transaction() as session,
            httpx.AsyncClient(
                timeout=WEBHOOK_TIMEOUT, transport=PublicOnly()
            ) as client,
        ):
            sender = Sender(client, get_settings(), now)
            await send_alerts(AsyncStatsService(session, now), sender)

    @scheduled(every=CHECK_EVERY)
    async def liveness(self) -> None:
        now = utcnow()
        async with (
            transaction() as session,
            httpx.AsyncClient(
                timeout=LIVENESS_TIMEOUT,
                follow_redirects=True,
                headers={"user-agent": "Passerby liveness check"},
                transport=PublicOnly(own=get_settings().public_url),
            ) as sites,
            httpx.AsyncClient(timeout=WEBHOOK_TIMEOUT, transport=PublicOnly()) as hooks,
        ):
            changes = await check_sites(session, sites, now)
            await session.commit()  # the checks stay, should a message fail
            for change in changes:
                text = incident_alert(change, "UTC", "").text
                log.log(logging.WARNING if change.opened else logging.INFO, text)
            await send_incidents(session, Sender(hooks, get_settings(), now), changes)

    @scheduled(every=DOMAINS_EVERY)
    async def domains(self) -> None:
        async with (
            transaction() as session,
            httpx.AsyncClient(
                timeout=LIVENESS_TIMEOUT,
                follow_redirects=True,  # registries move their servers
                headers={"user-agent": "Passerby"},
                transport=PublicOnly(),
            ) as registries,
        ):
            await check_domains(session, registries)

    @scheduled(every=REPORTS_EVERY)
    async def reports(self) -> None:
        settings = get_settings()
        if not settings.sends_mail:
            return
        now = utcnow()
        async with transaction() as session:
            await send_reports(AsyncStatsService(session, now), settings)

    @scheduled(every=DEMO_EVERY)
    async def demo(self) -> None:
        settings = get_settings()
        if not settings.demo:
            return
        if not self.announced:
            print(announcement(settings), file=sys.stderr, flush=True)
            self.announced = True
        async with transaction() as session:
            rng = random.Random()  # noqa: S311 - made-up visits: nothing secret
            await tick(session, settings, utcnow(), rng)
