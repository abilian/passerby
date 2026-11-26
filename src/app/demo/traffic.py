"""The demo's visits: their history (`seed`), then those of each minute
(`live`).

The hits go through ingest, as the tracker's would: the filtering, the daily
salts and the grouping into visits apply. Their addresses are made up (in
fd00::/16, unique local IPv6) with a country and a network written into
them, which `Places` reads back where the GeoIP databases would.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import math
import secrets
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from ipaddress import IPv4Address, IPv6Address
from itertools import batched
from operator import itemgetter
from typing import TYPE_CHECKING
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from app.accounts.models import as_utc, user_with_email
from app.accounts.roles import Permission
from app.accounts.users import create_user
from app.demo.sites import (
    BROWSERS,
    COUNTRIES,
    CRAWLERS,
    HEADLESS,
    HOSTING,
    NETWORK_NAMES,
    PROJECTS,
    SPAM_REFERRER,
    VISITORS,
    DemoProject,
)
from app.housekeeping.retention import record
from app.liveness.models import Incident, LivenessCheck
from app.organizations.access import Access
from app.projects.models import HostPattern, Project, ProjectLabel, Site
from app.reporting.models import Annotation, Funnel, Goal
from app.sharing.models import ShareLink
from app.tracking.geoip import GeoInfo
from app.tracking.ingest import Hit, Ingestor, PageMeasures
from app.tracking.models import Visit

if TYPE_CHECKING:
    import random
    from collections.abc import Iterable

    from neozen.storage.sqlalchemy.models import Organization
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.accounts.models import User
    from app.config import Settings

log = logging.getLogger(__name__)

TZ = ZoneInfo("Europe/Paris")
DAYS = 90
# The share link of the first project: the demo's public page.
SHARE_TOKEN = "northwind-coffee"  # noqa: S105 - public: the demo's page
# Who owns the projects that a demo instance makes (`tick`).
OWNER_EMAIL = "demo@example.com"
# The CNIL's 25 months, for the projects in consent-exempt mode.
RETENTION_DAYS = 760
# Of a day's visits, the share that starts in each hour, local time.
HOURS: tuple[float, ...] = (1, 0.6, 0.4, 0.3, 0.3, 0.5, 1, 2, 3.5, 4.5, 5, 5)
HOURS += (4.5, 4.5, 5, 5, 4.8, 4.5, 4.2, 4.5, 4.8, 4, 3, 2)
# Visits grow by this much over DAYS: the first day has 1 / (1 + GROWTH) of
# today's.
GROWTH = 0.25
# The chance that a visit takes its journey's next step.
KEEP_GOING = 0.6
# The newsletter goes out every other Tuesday, and brings this many visits
# more that day.
NEWSLETTER_BOOST = 0.5
# The history is written this many hits per transaction, with a pause after
# each: SQLite takes one write at a time, and a write that waits for its
# turn tries again only every 100 ms or so. The app's own writes (a
# sign-in, the tracker's hits) get their turn in the pause, instead of
# timing out after 5 seconds.
CHUNK = 250
PAUSE = 0.15  # seconds
LIVENESS_EVERY = timedelta(minutes=5)
LIVENESS_KEPT = timedelta(days=30)

PREFIX = 0xFD00


def address(country: str, asn: int, rng: random.Random) -> IPv6Address:
    """A made-up address, which `Places` finds in this country and network."""
    code = int.from_bytes(country.encode(), "big")
    return IPv6Address(PREFIX << 112 | code << 96 | asn << 64 | rng.getrandbits(64))


class Places:
    """Where the made-up addresses are: written in them."""

    def lookup(self, ip: IPv4Address | IPv6Address) -> GeoInfo:
        value = int(ip)
        if ip.version != 6 or value >> 112 != PREFIX:
            return GeoInfo()
        country = (value >> 96 & 0xFFFF).to_bytes(2, "big").decode()
        asn = value >> 64 & 0xFFFFFFFF
        return GeoInfo(country, asn, NETWORK_NAMES.get(asn, ""))


@dataclass(frozen=True)
class Visitor:
    ip: IPv6Address
    user_agent: str
    language: str
    screen: str
    webdriver: bool = False
    pages: int = 99  # at most
    referrer: str | None = None  # whatever the journey's source


def pick[T](rng: random.Random, weighted: tuple[tuple[T, int], ...]) -> T:
    values, weights = zip(*weighted, strict=True)
    return rng.choices(values, weights)[0]


def visitor(countries: tuple[tuple[str, int], ...], rng: random.Random) -> Visitor:
    kind = pick(rng, VISITORS)
    country = pick(rng, countries)
    language, networks = COUNTRIES[country]
    weights = [weight for weight, _, _ in BROWSERS]
    _, user_agent, screens = rng.choices(BROWSERS, weights)[0]
    screen = rng.choice(screens.split())
    ip = address(country, rng.choice(networks)[0], rng)
    if kind == "crawler":
        return Visitor(ip, rng.choice(CRAWLERS), "", "", pages=1)
    if kind == "headless":
        return Visitor(ip, HEADLESS, "en", "desktop", webdriver=True, pages=2)
    if kind == "hosting":
        country, asn, _ = rng.choice(HOSTING)
        return Visitor(address(country, asn, rng), user_agent, "en", screen, pages=2)
    if kind == "spam":
        return Visitor(
            ip, user_agent, language, screen, pages=1, referrer=SPAM_REFERRER
        )
    return Visitor(ip, user_agent, language, screen)


def accept_language(language: str) -> str:
    if language in {"", "en"}:
        return "en-US,en;q=0.9" if language else ""
    return f"{language},en;q=0.8"


def fill(
    text: str,
    fills: dict[str, tuple[str, ...]],
    chosen: dict[str, str],
    rng: random.Random,
) -> str:
    """The text, with each "{name}" replaced, the same way through a visit."""
    for name, values in fills.items():
        if "{" + name + "}" in text:
            text = text.replace(
                "{" + name + "}", chosen.setdefault(name, rng.choice(values))
            )
    return text


def measures(slow: bool, rng: random.Random) -> PageMeasures:
    """How a page went: the Web Vitals, and how far down it was read."""
    return PageMeasures(
        scroll=rng.randint(30, 100),
        lcp_ms=round(rng.lognormvariate(math.log(2600 if slow else 1400), 0.4)),
        inp_ms=round(rng.lognormvariate(math.log(90), 0.6)),
        cls=round(min(rng.expovariate(25), 1.0), 3),
    )


def visit(
    project: DemoProject,
    start: datetime,
    rng: random.Random,
    referrer: str | None = None,
    campaign: str = "",
) -> list[tuple[datetime, Hit]]:
    """One visit's hits, from `start`: page views, events, and the heartbeat
    that ends each page."""
    who = visitor(project.countries, rng)
    steps = pick(rng, project.journeys)
    source = who.referrer or referrer
    if source is None:
        source = pick(rng, project.sources)
    base = Hit(
        url="",
        ip=who.ip,
        user_agent=who.user_agent,
        accept_language=accept_language(who.language),
        webdriver=who.webdriver,
    )
    chosen: dict[str, str] = {}
    hits: list[tuple[datetime, Hit]] = []
    at, url, pages = start, "", 0
    for step in steps:
        if hits and rng.random() > KEEP_GOING:
            break
        value = fill(step.value, project.fills, chosen, rng)
        if step.kind in {"page", "missing"}:
            if pages == who.pages:
                break
            if not pages and campaign:
                value, source = f"{value}?{campaign}", ""
            path = urlsplit(value).path
            slow = any(path.startswith(prefix) for prefix in project.slow)
            event_id = secrets.token_hex(8)
            load_time = round(rng.lognormvariate(math.log(900 if slow else 450), 0.5))
            view = replace(
                base,
                url=value,
                referrer=source if not pages else url,
                load_time=load_time,
                event_id=event_id,
                screen=who.screen,
                language=who.language,
                not_found=step.kind == "missing",
                optout_shown=path == "/privacy/",
            )
            hits.append((at, view))
            url, pages = value, pages + 1
            stay = timedelta(seconds=min(rng.lognormvariate(math.log(35), 0.9), 600))
            if who.pages > 1:  # crawlers and spam load the page, no more
                heartbeat = replace(
                    base, url=value, event_id=event_id, page=measures(slow, rng)
                )
                hits.append((at + stay, heartbeat))
            at += stay
        elif url and who.pages > 1:  # done on the page, before its heartbeat
            name = {"out": "Outbound link", "download": "File download"}.get(
                step.kind, value
            )
            properties = {
                key: fill(v, project.fills, chosen, rng)
                for key, v in step.properties.items()
            }
            if step.kind != "event":
                properties = {"url": value}
            event = replace(
                base,
                url=url,
                event_id=secrets.token_hex(8),
                event_name=name,
                properties=properties,
            )
            hits.append((at - timedelta(seconds=2), event))
    return hits


# ----- When -----


def is_newsletter_day(day: date) -> bool:
    return day.weekday() == 1 and day.toordinal() // 7 % 2 == 0


def daily(project: DemoProject, day: date, today: date) -> float:
    """How many visits the project gets on that day, on average."""
    visits = (
        project.visits_per_day
        * (1 + GROWTH * (1 - (today - day).days / DAYS))
        / (1 + GROWTH)
    )
    if day.weekday() >= 5:
        visits *= project.weekend
    if project.newsletter and is_newsletter_day(day):
        visits *= 1 + NEWSLETTER_BOOST
    if project.spike and (today - day).days == project.spike[0]:
        visits *= 1 + project.spike[1]
    return visits


def landing(
    project: DemoProject, day: date, today: date, rng: random.Random
) -> tuple[str | None, str]:
    """What brought a visit that day, if the newsletter or a spike did: its
    referrer, and its campaign parameters."""
    if project.spike and (today - day).days == project.spike[0]:
        _, more, referrer, _ = project.spike
        if rng.random() < more / (1 + more):
            return referrer, ""
    if (
        project.newsletter
        and is_newsletter_day(day)
        and rng.random() < NEWSLETTER_BOOST / (1 + NEWSLETTER_BOOST)
    ):
        campaign = day.strftime("%B").lower()
        return None, f"utm_source=newsletter&utm_medium=email&utm_campaign={campaign}"
    return None, ""


def poisson(mean: float, rng: random.Random) -> int:
    """How many visits come, for this many on average."""
    if mean > 30:
        return max(0, round(rng.gauss(mean, math.sqrt(mean))))
    count, threshold, product = 0, math.exp(-mean), rng.random()
    while product > threshold:
        count += 1
        product *= rng.random()
    return count


def moment(day: date, rng: random.Random) -> datetime:
    """When a visit of that day starts, in UTC."""
    hour = rng.choices(range(24), HOURS)[0]
    local = datetime.combine(day, time(hour, rng.randrange(60), rng.randrange(60)), TZ)
    return local.astimezone(UTC)


# ----- Into the database -----


class DemoError(ValueError):
    """The demo can't be made; the message says why."""


async def _record(
    db: AsyncSession, settings: Settings, hits: Iterable[tuple[datetime, Hit]]
) -> None:
    """Hits, in the order of their times."""
    ingestor = Ingestor(db, settings, Places())
    for at, hit in hits:
        await record(ingestor, hit, at)


async def tick(
    db: AsyncSession, settings: Settings, now: datetime, rng: random.Random
) -> int:
    """A demo instance's minute: the first time, its projects with their
    history (a few minutes), then the minute's visits; how many."""
    if await is_seeded(db):
        return await live(db, settings, now, rng)
    log.info("The demo's projects and their history: a few minutes")
    visits = await seed(db, settings, await demo_owner(db), now, DAYS, rng)
    log.info("The demo has filled in: %s/share/%s/", settings.public_url, SHARE_TOKEN)
    return visits


# The demo's projects: those that claim its hostnames.
DEMO_PROJECTS = select(HostPattern.project_id).where(
    HostPattern.pattern.in_([p for project in PROJECTS for p in project.patterns])
)
# The project whose report the share link opens.
SHOP = select(HostPattern.project_id).where(
    HostPattern.pattern == PROJECTS[0].patterns[0]
)


async def is_seeded(db: AsyncSession) -> bool:
    """The demo is there: its share link, made once its history is."""
    link = select(ShareLink.id).where(ShareLink.token == SHARE_TOKEN)
    return await db.scalar(link) is not None


def sign_in_token(settings: Settings) -> str:
    """The token of the owner's sign-in link, which a demo instance prints
    at start: from SECRET_KEY, so it changes with the key."""
    key = settings.secret_key.encode()
    return hmac.new(key, b"demo sign-in", hashlib.sha256).hexdigest()


def sign_in_path(settings: Settings) -> str:
    """The sign-in link's path (`AuthController.demo`)."""
    return f"/auth/demo/{sign_in_token(settings)}"


def announcement(settings: Settings) -> str:
    """What a demo instance prints at each start, apart from its log: how to
    sign in, and its public report."""
    base = settings.public_url
    return (
        "\n  The demo of Abilian Analytics\n\n"
        f"  Sign in without a password:\n    {base}{sign_in_path(settings)}\n\n"
        "  The public report, once the demo has filled in:\n"
        f"    {base}/share/{SHARE_TOKEN}/\n"
    )


async def demo_owner(db: AsyncSession) -> User:
    """The account that owns the demo's projects: made without a password.
    On a demo instance, the sign-in link signs in to it (`sign_in_path`)."""
    owner = await db.scalar(user_with_email(OWNER_EMAIL))
    return owner or await create_user(db, OWNER_EMAIL, None)


async def seed(
    db: AsyncSession,
    settings: Settings,
    owner: User,
    now: datetime,
    days: int,
    rng: random.Random,
) -> int:
    """Create the demo's projects in the owner's organization, with `days`
    days of visits, then the share link; how many visits. The history is
    committed a few hundred hits at a time (CHUNK), so that the database is
    never locked for long (SQLite locks all of it for a write), and a fill
    cut short picks up where it stopped."""
    if await is_seeded(db):
        msg = "The demo's projects are there already."
        raise DemoError(msg)
    if await db.scalar(DEMO_PROJECTS.limit(1)) is None:
        own, *_ = await Access(db).organizations(owner, Permission.CREATE)
        for demo in PROJECTS:
            project = await _create(db, demo, own, now, days)
            if demo.monitored and settings.public_url:
                await _monitor(
                    db, project, demo.monitored, settings.public_url, now, rng
                )
    visits = await _history(db, settings, now, days, rng)
    db.add(
        ShareLink(project_id=await db.scalar(SHOP), token=SHARE_TOKEN, label="The demo")
    )
    return visits


async def _create(
    db: AsyncSession, demo: DemoProject, own: Organization, now: datetime, days: int
) -> Project:
    """The project, its label, goals and funnel, and the notes on its chart."""
    project = Project(
        name=demo.name,
        organization_id=own.id,
        host_patterns=[HostPattern(pattern=pattern) for pattern in demo.patterns],
        consent_exempt=demo.consent_exempt,
        retention_days=RETENTION_DAYS if demo.consent_exempt else None,
    )
    db.add(project)
    await db.flush()
    db.add(ProjectLabel(project_id=project.id, name=demo.label))
    db.add_all(
        Goal(project_id=project.id, kind=kind, value=value)
        for kind, value in demo.goals
    )
    if demo.funnel:
        name, steps = demo.funnel
        db.add(
            Funnel(
                project_id=project.id,
                name=name,
                steps=[[kind.value, value] for kind, value in steps],
            )
        )
    today = now.astimezone(TZ).date()
    for back in reversed(range(days)):  # today last
        day = today - timedelta(days=back)
        if demo.newsletter and is_newsletter_day(day):
            note = (datetime.combine(day, time(9), TZ), "Newsletter sent")
        elif demo.spike and back == demo.spike[0]:
            note = (datetime.combine(day, time(15), TZ), demo.spike[3])
        else:
            continue
        db.add(Annotation(project_id=project.id, at=note[0], text=note[1]))
    return project


async def _history(
    db: AsyncSession, settings: Settings, now: datetime, days: int, rng: random.Random
) -> int:
    """`days` days of visits, up to `now`, CHUNK hits per transaction;
    how many."""
    today = now.astimezone(TZ).date()
    # A fill cut short goes on from the last hit it wrote.
    last = await db.scalar(
        select(func.max(Visit.last_seen_at)).where(Visit.project_id.in_(DEMO_PROJECTS))
    )
    since = as_utc(last) if last else now - timedelta(days=days + 1)
    visits = 0
    for back in reversed(range(days)):  # today last
        day = today - timedelta(days=back)
        if day < since.astimezone(TZ).date():
            continue
        hits: list[tuple[datetime, Hit]] = []
        for demo in PROJECTS:
            for _ in range(poisson(daily(demo, day, today), rng)):
                start = moment(day, rng)
                if since < start < now:
                    hits += visit(demo, start, rng, *landing(demo, day, today, rng))
                    visits += 1
        ended = sorted(((at, hit) for at, hit in hits if at <= now), key=itemgetter(0))
        for chunk in batched(ended, CHUNK):
            await _record(db, settings, chunk)
            await db.commit()
            db.expunge_all()  # written: keep the session small
            await asyncio.sleep(PAUSE)
    return visits


async def live(
    db: AsyncSession, settings: Settings, now: datetime, rng: random.Random
) -> int:
    """The visits of the last minute; how many. Each has ended by `now`."""
    local = now.astimezone(TZ)
    hits: list[tuple[datetime, Hit]] = []
    visits = 0
    for demo in PROJECTS:
        per_minute = (
            daily(demo, local.date(), local.date())
            * HOURS[local.hour]
            / sum(HOURS)
            / 60
        )
        for _ in range(poisson(per_minute, rng)):
            ones = visit(
                demo, now, rng, *landing(demo, local.date(), local.date(), rng)
            )
            shift = (
                max(at for at, _ in ones) - now + timedelta(seconds=rng.uniform(0, 60))
            )
            hits += [(at - shift, hit) for at, hit in ones]
            visits += 1
    await _record(db, settings, sorted(hits, key=itemgetter(0)))
    return visits


async def _monitor(
    db: AsyncSession,
    project: Project,
    hostname: str,
    public_url: str,
    now: datetime,
    rng: random.Random,
) -> None:
    """Watch the site, through the demo's own health page (the made-up site
    can't answer), with LIVENESS_KEPT of checks before, and one incident."""
    site = Site(
        project_id=project.id,
        hostname=hostname,
        liveness_url=f"{public_url.rstrip('/')}/health",
    )
    db.add(site)
    await db.flush()
    down_from = now - timedelta(days=9, hours=3)
    down_until = down_from + timedelta(minutes=14)
    expires = now + timedelta(days=47)
    at = now - LIVENESS_KEPT
    while at < now:
        down = down_from <= at < down_until
        db.add(
            LivenessCheck(
                site_id=site.id,
                checked_at=at,
                ok=not down,
                status=503 if down else 200,
                response_ms=round(rng.lognormvariate(math.log(180), 0.3)),
                reason="503" if down else "",
                cert_expires_at=expires,
            )
        )
        at += LIVENESS_EVERY
    db.add(
        Incident(
            site_id=site.id, started_at=down_from, ended_at=down_until, reason="503"
        )
    )
