"""The ingest pipeline against a real database."""

from __future__ import annotations

import dataclasses
from datetime import timedelta
from ipaddress import ip_address
from typing import TYPE_CHECKING, Any

import pytest
from neozen.storage.sqlalchemy.models import Organization
from sqlalchemy import func, select

from passerby.accounts.models import User
from passerby.accounts.users import personal_organization
from passerby.config import Settings
from passerby.filtering.models import (
    BlockedCountry,
    ExcludedReason,
    HostingNetwork,
    SpamReferrer,
)
from passerby.projects.models import (
    HostPattern,
    Project,
    Site,
    StatusEnum,
    UnclaimedHost,
)
from passerby.tracking.geoip import GeoInfo, GeoIP
from passerby.tracking.ingest import (
    MAX_UNCLAIMED_HOSTS,
    Hit,
    Ingestor,
    IPAddress,
    Outcome,
)
from passerby.tracking.models import DailySalt, Event, EventType, Visit
from tests.b_integration.conftest import NOW

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.anyio

FIREFOX = "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0"


# Where the tests' addresses are; the others are in France, on a
# residential network.
PLACES = {
    "198.51.100.9": GeoInfo(country="CN", asn=3215, asn_org="Orange"),
    "198.51.100.10": GeoInfo(country="FR", asn=64500, asn_org="A host"),
    "198.51.100.11": GeoInfo(country="FR", asn=64501, asn_org="Another host"),
    "198.51.100.12": GeoInfo(country="DE", asn=3215, asn_org="Orange"),
}


class FakeGeoIP(GeoIP):
    def __init__(self) -> None:
        pass

    def lookup(self, ip: IPAddress) -> GeoInfo:
        return PLACES.get(str(ip), GeoInfo(country="FR", asn=3215, asn_org="Orange"))


def hit(url: str = "https://a.lab.example.com/page", **overrides: Any) -> Hit:
    origin = "https://" + url.split("/")[2] if "://" in url else None
    base = Hit(
        url=url,
        referrer="https://search.example.org/?q=x",
        load_time=120.0,
        event_id="e1",
        ip=ip_address("203.0.113.7"),
        user_agent=FIREFOX,
        accept_language="fr",
        origin=origin,
    )
    return dataclasses.replace(base, **overrides)


async def make_project(
    db: AsyncSession, *patterns: str, name: str = "Lab", **fields: object
) -> Project:
    organization = await db.scalar(select(Organization))
    if organization is None:
        user = User.new("u@example.com", "u")
        db.add(user)
        await db.flush()
        organization = await personal_organization(db, user)
    project = Project(
        name=name,
        organization_id=organization.id,
        host_patterns=[HostPattern(pattern=p) for p in patterns],
        **fields,
    )
    db.add(project)
    await db.flush()
    return project


@pytest.fixture
def ingestor(db_session: AsyncSession) -> Ingestor:
    settings = Settings(DATABASE_URL="sqlite+aiosqlite:///:memory:", DEBUG=True)
    return Ingestor(db_session, settings, FakeGeoIP())


async def count(db: AsyncSession, model: type) -> int:
    return await db.scalar(select(func.count()).select_from(model)) or 0


async def test_records_a_page_view(db_session, ingestor) -> None:
    project = await make_project(db_session, "*.lab.example.com")

    assert await ingestor.record(hit(), NOW) is Outcome.RECORDED

    visit = (await db_session.scalars(select(Visit))).one()
    event = (await db_session.scalars(select(Event))).one()
    site = (await db_session.scalars(select(Site))).one()
    assert site.hostname == "a.lab.example.com"
    assert site.project_id == project.id
    assert (visit.country, visit.browser, visit.is_bounce) == ("FR", "Firefox", True)
    assert visit.excluded_reason is None
    assert (event.path, event.load_time) == ("/page", 120.0)
    assert event.referrer == "https://search.example.org/"  # the search left out
    assert event.referrer_host == "search.example.org"


async def test_keeps_only_the_utm_parameters(db_session, ingestor) -> None:
    """The others can carry personal data: an email, a token, a search."""
    await make_project(db_session, "*.lab.example.com")
    url = "https://a.lab.example.com/reset?token=s3cret&utm_source=mail&email=a%40b.c"

    await ingestor.record(hit(url), NOW)

    event = (await db_session.scalars(select(Event))).one()
    assert event.query == "utm_source=mail"


async def test_most_specific_pattern_wins(db_session, ingestor) -> None:
    await make_project(db_session, "*.example.com", name="All")
    lab = await make_project(db_session, "*.lab.example.com", name="Lab")

    await ingestor.record(hit(), NOW)

    assert (await db_session.scalars(select(Visit))).one().project_id == lab.id


async def test_a_hostname_beats_the_wildcard_over_it(db_session, ingestor) -> None:
    lab = await make_project(db_session, "*.lab.example.com", name="Lab")
    a = await make_project(db_session, "a.lab.example.com", name="A")

    await ingestor.record(hit("https://a.lab.example.com/"), NOW)
    await ingestor.record(
        hit("https://b.lab.example.com/", ip=ip_address("203.0.113.8")), NOW
    )

    by_site = dict(
        (await db_session.execute(select(Site.hostname, Site.project_id)))
        .tuples()
        .all()
    )
    assert by_site == {"a.lab.example.com": a.id, "b.lab.example.com": lab.id}


async def test_www_matches_the_bare_pattern(db_session, ingestor) -> None:
    await make_project(db_session, "example.com")

    outcome = await ingestor.record(hit("https://www.example.com/"), NOW)

    assert outcome is Outcome.RECORDED
    assert (await db_session.scalars(select(Site))).one().hostname == "example.com"


async def test_unclaimed_hostname_is_counted_not_recorded(db_session, ingestor) -> None:
    await ingestor.record(hit("https://new.example.net/"), NOW)
    outcome = await ingestor.record(hit("https://new.example.net/x"), NOW)

    assert outcome is Outcome.UNCLAIMED
    host = (await db_session.scalars(select(UnclaimedHost))).one()
    assert (host.hostname, host.hits) == ("new.example.net", 2)
    assert await count(db_session, Visit) == 0


async def test_localhost_is_not_even_counted(db_session, ingestor) -> None:
    outcome = await ingestor.record(hit("http://localhost:8000/"), NOW)

    assert outcome is Outcome.UNTRACKABLE
    assert await count(db_session, UnclaimedHost) == 0


async def test_localhost_counts_when_a_project_claims_it(db_session, ingestor) -> None:
    await make_project(db_session, "localhost")

    outcome = await ingestor.record(hit("http://localhost:8000/"), NOW)

    assert outcome is Outcome.RECORDED


@pytest.mark.parametrize("origin", ["https://evil.example.org", "", "https://[x"])
async def test_forged_origin(db_session, ingestor, origin: str) -> None:
    await make_project(db_session, "*.lab.example.com")

    assert await ingestor.record(hit(origin=origin), NOW) is Outcome.FORGED


async def test_pixel_hits_have_no_origin_to_check(db_session, ingestor) -> None:
    await make_project(db_session, "*.lab.example.com")

    assert await ingestor.record(hit(origin=None), NOW) is Outcome.RECORDED


@pytest.mark.parametrize(
    "url", ["", "ftp://a.lab.example.com/", "/relative", "https://[x/"]
)
async def test_invalid_url(db_session, ingestor, url: str) -> None:
    assert await ingestor.record(hit(url=url, origin=None), NOW) is Outcome.INVALID


async def test_a_referrer_that_isnt_an_address_is_left_out(
    db_session, ingestor
) -> None:
    await make_project(db_session, "*.lab.example.com")

    assert await ingestor.record(hit(referrer="http://[x/"), NOW) is Outcome.RECORDED

    event = (await db_session.scalars(select(Event))).one()
    assert (event.referrer, event.referrer_host) == ("", "")


async def test_dnt(db_session, ingestor) -> None:
    await make_project(db_session, "*.lab.example.com")

    assert await ingestor.record(hit(dnt=True), NOW) is Outcome.DNT
    assert await count(db_session, Visit) == 0


async def test_dnt_ignored_when_the_project_says_so(db_session, ingestor) -> None:
    await make_project(db_session, "*.lab.example.com", respect_dnt=False)

    assert await ingestor.record(hit(dnt=True), NOW) is Outcome.RECORDED


async def test_ignored_ip(db_session, ingestor) -> None:
    await make_project(db_session, "*.lab.example.com", ignored_ips="203.0.113.0/24")

    assert await ingestor.record(hit(), NOW) is Outcome.IGNORED_IP


async def test_ignored_paths(db_session, ingestor) -> None:
    await make_project(db_session, "*.lab.example.com", ignored_paths="/admin/*, /p")

    ignored = [
        await ingestor.record(hit(url), NOW)
        for url in (
            "https://a.lab.example.com/admin/users",
            "https://a.lab.example.com/p?x=1",
            "https://a.lab.example.com/page",  # not /p
        )
    ]

    assert ignored == [Outcome.IGNORED_PATH, Outcome.IGNORED_PATH, Outcome.RECORDED]


async def test_a_hostname_moved_to_another_project_gets_a_site_there(
    db_session, ingestor
) -> None:
    """The first project keeps its site, and the history recorded there."""
    lab = await make_project(db_session, "*.lab.example.com", name="Lab")
    await ingestor.record(hit("https://a.lab.example.com/"), NOW)
    a = await make_project(db_session, "a.lab.example.com", name="A")

    later = NOW + timedelta(hours=1)
    await ingestor.record(hit("https://a.lab.example.com/", event_id="e2"), later)

    sites = (await db_session.execute(select(Site.project_id, Site.id))).tuples()
    site_of = dict(sites.all())
    events = (
        await db_session.execute(select(Event.project_id, Event.site_id))
    ).tuples()
    assert sorted(events.all()) == sorted(site_of.items())
    assert set(site_of) == {lab.id, a.id}


async def test_the_opt_out_page_is_noted_hourly(db_session, ingestor) -> None:
    """Each note writes the site's row, which every hit to it then waits on."""
    await make_project(db_session, "*.lab.example.com")

    noted = []
    for minutes in (0, 30, 61):
        shown = hit(optout_shown=True, event_id=f"e{minutes}")
        await ingestor.record(shown, NOW + timedelta(minutes=minutes))
        noted.append(await db_session.scalar(select(Site.optout_seen_at)))

    assert noted == [NOW, NOW, NOW + timedelta(minutes=61)]


async def test_archived_site(db_session, ingestor) -> None:
    """An archived site records nothing; the project's other sites do."""
    project = await make_project(db_session, "*.lab.example.com")
    db_session.add(
        Site(project_id=project.id, hostname="old.lab.example.com", archived_at=NOW)
    )
    await db_session.flush()

    archived = await ingestor.record(hit("https://old.lab.example.com/"), NOW)
    other = await ingestor.record(hit("https://a.lab.example.com/", event_id="e2"), NOW)

    assert (archived, other) == (Outcome.INACTIVE, Outcome.RECORDED)
    assert await count(db_session, Visit) == 1


async def test_a_consent_exempt_project_keeps_less(db_session, ingestor) -> None:
    """No campaign parameters, and the referrer's host alone."""
    await make_project(db_session, "*.lab.example.com", consent_exempt=True)

    await ingestor.record(
        hit("https://a.lab.example.com/page?utm_source=news&utm_campaign=x"), NOW
    )

    event = (await db_session.scalars(select(Event))).one()
    visit = (await db_session.scalars(select(Visit))).one()
    assert (event.query, visit.entry_query) == ("", "")
    assert (event.referrer, event.referrer_host) == ("", "search.example.org")


async def test_archived_project(db_session, ingestor) -> None:
    await make_project(db_session, "*.lab.example.com", status=StatusEnum.ARCHIVED)

    assert await ingestor.record(hit(), NOW) is Outcome.INACTIVE


async def test_heartbeat_extends_the_event(db_session, ingestor) -> None:
    await make_project(db_session, "*.lab.example.com")
    later = NOW + timedelta(seconds=15)

    await ingestor.record(hit(), NOW)
    await ingestor.record(hit(referrer=""), later)

    event = (await db_session.scalars(select(Event))).one()
    visit = (await db_session.scalars(select(Visit))).one()
    assert await count(db_session, Event) == 1
    assert event.last_seen_at == later
    assert visit.last_seen_at == later
    assert visit.is_bounce


async def test_a_late_heartbeat_starts_no_visit(db_session, ingestor) -> None:
    """A tab hidden for long, or open across midnight UTC (a new salt), sends
    the heartbeat of a page view whose visit has ended: dropped."""
    await make_project(db_session, "*.lab.example.com")
    beat = hit(referrer="", heartbeat=True)

    await ingestor.record(hit(), NOW)
    late = await ingestor.record(beat, NOW + timedelta(minutes=31))
    next_day = await ingestor.record(beat, NOW + timedelta(days=1))

    assert (late, next_day) == (Outcome.EXPIRED, Outcome.EXPIRED)
    assert (await count(db_session, Visit), await count(db_session, Event)) == (1, 1)


async def test_a_heartbeat_of_another_visit_adds_no_page_view(
    db_session, ingestor
) -> None:
    """The visit found isn't the page view's: nothing changes in it."""
    await make_project(db_session, "*.lab.example.com")
    await ingestor.record(hit(), NOW)
    later = NOW + timedelta(minutes=31)
    await ingestor.record(hit(event_id="e2"), later)  # a new visit

    outcome = await ingestor.record(hit(heartbeat=True), later)

    assert outcome is Outcome.EXPIRED
    assert await count(db_session, Event) == 2
    assert all((await db_session.scalars(select(Visit.is_bounce))).all())


async def test_second_page_view_ends_the_bounce(db_session, ingestor) -> None:
    """Also what an SPA route change looks like: a new event id."""
    await make_project(db_session, "*.lab.example.com")

    await ingestor.record(hit(), NOW)
    await ingestor.record(
        hit(
            "https://a.lab.example.com/other",
            event_id="e2",
            referrer="https://a.lab.example.com/page",
        ),
        NOW + timedelta(seconds=30),
    )

    assert await count(db_session, Visit) == 1
    assert await count(db_session, Event) == 2
    assert not (await db_session.scalars(select(Visit))).one().is_bounce
    second = (
        await db_session.scalars(select(Event).where(Event.client_id == "e2"))
    ).one()
    assert (second.referrer, second.referrer_host) == ("", "")  # internal


async def test_a_visit_keeps_its_entry_and_exit_pages(db_session, ingestor) -> None:
    """The first page view gives the entry page and its campaign, the last the
    exit page; custom events and heartbeats change neither."""
    await make_project(db_session, "*.lab.example.com")
    first = hit("https://a.lab.example.com/landing?utm_source=news&id=7")

    await ingestor.record(first, NOW)
    await ingestor.record(first, NOW + timedelta(seconds=15))  # a heartbeat
    await ingestor.record(
        hit("https://a.lab.example.com/pricing", event_id="e2"),
        NOW + timedelta(seconds=30),
    )
    await ingestor.record(
        hit("https://a.lab.example.com/pricing", event_id="e3", event_name="Signup"),
        NOW + timedelta(seconds=40),
    )

    visit = (await db_session.scalars(select(Visit))).one()
    assert (visit.entry_path, visit.entry_query, visit.exit_path) == (
        "/landing", "utm_source=news", "/pricing",
    )  # fmt: skip


async def test_one_visit_across_the_projects_sites(db_session, ingestor) -> None:
    await make_project(db_session, "*.lab.example.com")

    await ingestor.record(hit("https://a.lab.example.com/"), NOW)
    await ingestor.record(
        hit("https://b.lab.example.com/", event_id="e2"), NOW + timedelta(minutes=1)
    )

    assert await count(db_session, Visit) == 1
    assert await count(db_session, Site) == 2


async def test_a_visit_ends_after_inactivity(db_session, ingestor) -> None:
    await make_project(db_session, "*.lab.example.com")

    await ingestor.record(hit(), NOW)
    await ingestor.record(hit(event_id="e2"), NOW + timedelta(minutes=31))

    assert await count(db_session, Visit) == 2


async def test_different_visitors_get_different_visits(db_session, ingestor) -> None:
    await make_project(db_session, "*.lab.example.com")

    await ingestor.record(hit(), NOW)
    await ingestor.record(hit(ip=ip_address("198.51.100.1")), NOW)

    assert await count(db_session, Visit) == 2


async def test_salt_rotates_daily_and_old_salts_are_deleted(
    db_session, ingestor
) -> None:
    await make_project(db_session, "*.lab.example.com")

    for day in range(3):
        await ingestor.record(hit(), NOW + timedelta(days=day))

    hashes = set(await db_session.scalars(select(Visit.visitor_hash)))
    assert len(hashes) == 3
    days = set(await db_session.scalars(select(DailySalt.day)))
    assert days == {(NOW + timedelta(days=1)).date(), (NOW + timedelta(days=2)).date()}


async def test_bots_are_recorded_but_tagged(db_session, ingestor) -> None:
    await make_project(db_session, "*.lab.example.com")

    await ingestor.record(hit(user_agent="Googlebot/2.1"), NOW)

    visit = (await db_session.scalars(select(Visit))).one()
    assert visit.excluded_reason is ExcludedReason.BOT_UA
    assert (await db_session.scalars(select(Event))).one().excluded


async def test_the_unclaimed_list_is_capped(db_session, ingestor) -> None:
    """Anyone can send hits naming any hostname: the list can't grow forever.
    A full list still counts the hits of the hostnames it holds."""
    db_session.add_all(
        UnclaimedHost(hostname=f"{i}.example.net", hits=1, first_seen_at=NOW)
        for i in range(MAX_UNCLAIMED_HOSTS)
    )
    await db_session.flush()

    await ingestor.record(hit("https://new.example.net/"), NOW)
    await ingestor.record(hit("https://0.example.net/"), NOW)

    assert await count(db_session, UnclaimedHost) == MAX_UNCLAIMED_HOSTS
    listed = await db_session.scalar(
        select(UnclaimedHost.hits).where(UnclaimedHost.hostname == "0.example.net")
    )
    assert listed == 2


@pytest.mark.parametrize(
    ("url", "ip", "referrer", "reason"),
    [
        # The instance's lists, which its administrators keep.
        ("https://a.lab.example.com/", "198.51.100.10", "", ExcludedReason.DATACENTER),
        ("https://a.lab.example.com/", "198.51.100.9", "", ExcludedReason.COUNTRY),
        (
            "https://a.lab.example.com/",
            "203.0.113.7",
            "https://spam.example.net/x",
            ExcludedReason.REFERRER_SPAM,
        ),
        # The project's own, and only for it.
        ("https://a.shop.example.com/", "198.51.100.11", "", ExcludedReason.DATACENTER),
        ("https://a.shop.example.com/", "198.51.100.12", "", ExcludedReason.COUNTRY),
        ("https://a.lab.example.com/", "198.51.100.11", "", None),
        ("https://a.lab.example.com/", "198.51.100.12", "", None),
    ],
)
async def test_the_lists_in_the_database(
    db_session, ingestor, url: str, ip: str, referrer: str, reason
) -> None:
    await make_project(db_session, "*.lab.example.com")
    await make_project(
        db_session,
        "*.shop.example.com",
        name="Shop",
        blocked_countries="DE",
        excluded_asns="64501",
    )
    db_session.add_all([
        HostingNetwork(asn=64500, org="A host"),
        BlockedCountry(code="CN"),
        SpamReferrer(domain="spam.example.net"),
    ])  # fmt: skip
    await db_session.flush()

    await ingestor.record(hit(url, ip=ip_address(ip), referrer=referrer), NOW)

    visit = (await db_session.scalars(select(Visit))).one()
    assert visit.excluded_reason is reason


async def test_referrer_spam_is_tagged(db_session, ingestor) -> None:
    await make_project(db_session, "*.lab.example.com")

    await ingestor.record(hit(referrer="https://www.0-0.fr/offer"), NOW)

    visit = (await db_session.scalars(select(Visit))).one()
    assert visit.excluded_reason is ExcludedReason.REFERRER_SPAM


async def test_a_custom_event_joins_the_visit(db_session, ingestor) -> None:
    """Not a heartbeat of the page view, though the tracker's ids could
    collide; and the visit is no longer a bounce."""
    await make_project(db_session, "*.lab.example.com")
    await ingestor.record(hit(), NOW)

    signup = hit(event_name="Signup", properties={"plan": "pro"}, referrer="")
    await ingestor.record(signup, NOW + timedelta(seconds=5))

    events = list(await db_session.scalars(select(Event).order_by(Event.occurred_at)))
    visit = (await db_session.scalars(select(Visit))).one()
    assert [e.type for e in events] == [EventType.PAGEVIEW, EventType.CUSTOM]
    assert (events[1].name, events[1].properties) == ("Signup", {"plan": "pro"})
    assert events[1].path == "/page"
    assert await count(db_session, Visit) == 1
    assert visit.is_bounce is False
