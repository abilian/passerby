"""Time the reports on a busy synthetic site, on SQLite or PostgreSQL.

`generate` fills an empty database (for this only: it creates an admin with
a public password) with one project's visits: VISITS a day over DAYS days,
the busiest day SPIKE times more. `time` times a project report for each
range, and a filtered one.

    export DATABASE_URL=postgresql:///abilian_analytics_bench
    uv run python scripts/bench_reports.py generate --visits 30000 --days 60
    uv run python scripts/bench_reports.py time
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import io
import math
import random
import time
import uuid
from datetime import UTC, datetime, timedelta
from itertools import accumulate, count
from typing import Any
from zoneinfo import ZoneInfo

from alembic import command
from sqlalchemy import Connection, Engine, Table, create_engine, event, func, select
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from passerby.accounts.roles import Permission
from passerby.accounts.users import create_user
from passerby.config import get_settings
from passerby.db import alembic_config
from passerby.filtering.models import ExcludedReason
from passerby.organizations.access import Access
from passerby.projects.models import HostPattern, Project, Site
from passerby.reporting.filters import Filters
from passerby.reporting.periods import resolve_range
from passerby.reporting.stats import AsyncStatsService
from passerby.tracking.models import DeviceType, Event, Visit

TZ = ZoneInfo("Europe/Paris")
BATCH = 5000
PATHS = [f"/blog/post-{i}/" for i in range(2000)]
REFERRERS = [f"site{i}.example.org" for i in range(200)]
COUNTRIES = ["FR", "US", "DE", "GB", "IN", "BR", "CA", "ES", "IT", "NL", "JP", "CN"]
BROWSERS = ["Chrome", "Safari", "Firefox", "Edge", "Samsung Internet", "Opera"]
SYSTEMS = ["Windows", "Mac OS X", "iOS", "Android", "Linux"]
DEVICES = [DeviceType.DESKTOP, DeviceType.PHONE, DeviceType.TABLET]
CAMPAIGNS = ["utm_source=newsletter&utm_campaign=spring", "utm_source=mastodon"]
# Sequential ids: random ones (the app's uuid4) land all over the primary
# key indexes, which costs a disk write per row once they outgrow the cache.
IDS = (uuid.UUID(int=n) for n in count(1))


def zipf(values: list[str]) -> list[float]:
    """Cumulative weights: the first values far more frequent, as on a site."""
    return list(accumulate(1 / (rank + 1) for rank in range(len(values))))


PATH_WEIGHTS, REFERRER_WEIGHTS, COUNTRY_WEIGHTS = map(
    zipf, (PATHS, REFERRERS, COUNTRIES)
)


def sync_url() -> str:
    return get_settings().database_url.replace("+aiosqlite", "").replace("+asyncpg", "")


def one_visit(
    rng: random.Random, project_id: uuid.UUID, site_id: uuid.UUID, start: datetime
) -> tuple[dict, list[dict]]:
    """A visit and its page views: about three on average, half the visits
    one only; one visit in ten from a bot, left out of the reports."""
    pages = min(1 + int(rng.expovariate(0.5)), 50)
    excluded = rng.random() < 0.1
    visit_id = next(IDS)
    times = [start + timedelta(seconds=40 * i) for i in range(pages)]
    visit = {
        "id": visit_id,
        "project_id": project_id,
        "visitor_hash": f"{rng.getrandbits(64):016x}",
        "started_at": start,
        "last_seen_at": times[-1],
        "browser": rng.choice(BROWSERS),
        "os": rng.choice(SYSTEMS),
        "device_type": rng.choice(DEVICES),
        "country": rng.choices(COUNTRIES, cum_weights=COUNTRY_WEIGHTS)[0],
        "is_bounce": pages == 1,
        "excluded_reason": ExcludedReason.HEADLESS if excluded else None,
    }
    referrer = (
        rng.choices(REFERRERS, cum_weights=REFERRER_WEIGHTS)[0]
        if rng.random() < 0.4
        else ""
    )
    events = [
        {
            "id": next(IDS),
            "visit_id": visit_id,
            "project_id": project_id,
            "site_id": site_id,
            "excluded": excluded,
            "occurred_at": at,
            "last_seen_at": at,
            "path": rng.choices(PATHS, cum_weights=PATH_WEIGHTS)[0],
            "query": rng.choice(CAMPAIGNS) if i == 0 and rng.random() < 0.05 else "",
            "referrer": f"https://{referrer}/" if i == 0 and referrer else "",
            "referrer_host": referrer if i == 0 else "",
            "properties": {},
        }
        for i, at in enumerate(times)
    ]
    return visit, events


def generate(visits_per_day: int, days: int, spike: int) -> None:
    command.upgrade(alembic_config(), "head")
    engine = create_engine(sync_url())
    if engine.dialect.name == "sqlite":
        event.listen(engine, "connect", _fast_sqlite)
    project_id, site_id = asyncio.run(_create_project())
    tables = (Visit.__table__, Event.__table__)
    # Indexes are built once at the end, in one sorted pass, not row by row.
    indexes = [index for table in tables for index in table.indexes]
    with engine.begin() as conn:
        for index in indexes:
            index.drop(conn)

    rng = random.Random(42)  # noqa: S311 - synthetic data, not secrets
    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    started = time.perf_counter()
    for day in range(days, 0, -1):
        midnight = today - timedelta(days=day)
        visits_today = visits_per_day * (spike if day == days // 2 else 1)
        # More visits in the afternoon than at night.
        starts = sorted(
            midnight + timedelta(hours=_diurnal_hour(rng)) for _ in range(visits_today)
        )
        visits, events = [], []
        for start in starts:
            visit, its_events = one_visit(rng, project_id, site_id, start)
            visits.append(visit)
            events.extend(its_events)
        with engine.begin() as conn:
            insert_rows(conn, Visit.__table__, visits)
            insert_rows(conn, Event.__table__, events)
        elapsed = time.perf_counter() - started
        print(
            f"{midnight:%Y-%m-%d}: {visits_today} visits, {len(events)} events ({elapsed:.0f}s)"
        )

    with engine.begin() as conn:
        for index in indexes:
            index.create(conn)
        if engine.dialect.name == "postgresql":
            conn.exec_driver_sql("ANALYZE")
    print(f"indexes built ({time.perf_counter() - started:.0f}s)")


async def _create_project() -> tuple[uuid.UUID, uuid.UUID]:
    """The project and its site, an administrator's."""
    engine = create_async_engine(get_settings().async_database_url)
    async with AsyncSession(engine) as db:
        owner = await create_user(
            db, "bench@example.com", "bench-password", superuser=True
        )
        own, *_ = await Access(db).organizations(owner, Permission.CREATE)
        project = Project(
            name="Busy",
            organization_id=own.id,
            host_patterns=[HostPattern(pattern="busy.example.com")],
        )
        db.add(project)
        await db.flush()
        site = Site(project_id=project.id, hostname="busy.example.com")
        db.add(site)
        await db.flush()
        ids = project.id, site.id
        await db.commit()
    await engine.dispose()
    return ids


def insert_rows(conn: Connection, table: Table, rows: list[dict]) -> None:
    if conn.dialect.name == "postgresql":
        copy_rows(conn, table, rows)
        return
    for i in range(0, len(rows), BATCH):
        conn.execute(table.insert(), rows[i : i + BATCH])


def copy_rows(conn: Connection, table: Table, rows: list[dict]) -> None:
    """PostgreSQL's COPY, several times faster than INSERTs: the rows with
    the columns' defaults, converted as SQLAlchemy would, in CSV, where an
    unquoted empty field is NULL."""
    columns = [c for c in table.columns if c.name != "sa_orm_sentinel"]
    dialect = conn.dialect
    convert = [c.type.dialect_impl(dialect).bind_processor(dialect) for c in columns]
    defaults = {
        c.name: (c.default.arg if c.default.is_scalar else c.default.arg(None))
        for c in columns
        if c.default is not None
    }
    buffer = io.StringIO()
    writer = csv.writer(buffer, quoting=csv.QUOTE_NOTNULL)
    for row in rows:
        values = (row.get(c.name, defaults.get(c.name)) for c in columns)
        writer.writerow(
            value if value is None or proc is None else proc(value)
            for value, proc in zip(values, convert, strict=True)
        )
    buffer.seek(0)
    names = ", ".join(c.name for c in columns)
    cursor = conn.connection.dbapi_connection.cursor()
    cursor.copy_expert(
        f"COPY {table.name} ({names}) FROM STDIN WITH (FORMAT csv)", buffer
    )


def _fast_sqlite(connection: Any, _record: Any) -> None:
    """A scratch database: no need to survive a crash."""
    cursor = connection.cursor()
    cursor.execute("PRAGMA synchronous = OFF")
    cursor.execute("PRAGMA journal_mode = MEMORY")
    cursor.execute("PRAGMA cache_size = -500000")  # 500 MB
    cursor.close()


def _diurnal_hour(rng: random.Random) -> float:
    while True:
        hour = rng.uniform(0, 24)
        if rng.random() < 0.6 + 0.4 * math.sin((hour - 9) / 24 * 2 * math.pi):
            return hour


async def time_reports() -> None:
    """Each range's report, with its slowest queries."""
    queries: list[tuple[float, str]] = []

    @event.listens_for(Engine, "before_cursor_execute")
    def started(conn: Any, *_: Any) -> None:
        conn.info["started"] = time.perf_counter()

    @event.listens_for(Engine, "after_cursor_execute")
    def finished(conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        queries.append((time.perf_counter() - conn.info["started"], statement))

    engine = create_async_engine(get_settings().database_url)
    async with async_sessionmaker(engine)() as db:
        project = (
            await db.scalars(select(Project).where(Project.name == "Busy"))
        ).one()
        first_visit = await db.scalar(select(func.min(Visit.started_at)))
        now = datetime.now(UTC)
        cases = [(key, Filters()) for key in ("24h", "7d", "all")]
        cases.append(("7d", Filters(country="FR")))
        for key, filters in cases:
            period = resolve_range(key, TZ, now, first_visit=first_visit).period
            queries.clear()
            started_at = time.perf_counter()
            await AsyncStatsService(db, now).get_stats(project, period, TZ, filters)
            label = f"{key} {filters.active() or ''}"
            print(
                f"{label}: {time.perf_counter() - started_at:.2f}s, {len(queries)} queries",
                flush=True,
            )
            for seconds, statement in sorted(queries, reverse=True)[:3]:
                print(
                    f"  {seconds:6.2f}s {' '.join(statement.split())[:110]}", flush=True
                )
    await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    gen = sub.add_parser("generate")
    gen.add_argument("--visits", type=int, default=30000, help="visits a day")
    gen.add_argument("--days", type=int, default=60)
    gen.add_argument("--spike", type=int, default=20, help="the busiest day's factor")
    sub.add_parser("time")
    args = parser.parse_args()
    if args.command == "generate":
        generate(args.visits, args.days, args.spike)
    else:
        asyncio.run(time_reports())


if __name__ == "__main__":
    main()
