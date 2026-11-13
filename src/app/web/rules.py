"""Classify visits we don't want in the reports. First matching rule wins.

Rules are pure functions of facts about the first request of a visit, so
they can be tested alone and re-run later on stored visits.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import select

from app.models import (
    BlockedCountry,
    DeviceType,
    ExcludedReason,
    HostingNetwork,
    SpamReferrer,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from user_agents.parsers import UserAgent

    from app.models import Project

HEADLESS_MARKERS = ("headlesschrome", "phantomjs", "puppeteer", "playwright")
DATA_DIR = Path(__file__).parent / "data"


def read_list(name: str) -> list[str]:
    """A data file's entries: one per line, without comments or blanks."""
    lines = (DATA_DIR / name).read_text().splitlines()
    entries = (line.split("#", 1)[0].strip() for line in lines)
    return [entry for entry in entries if entry]


HOSTING_ASNS = frozenset(int(asn) for asn in read_list("hosting_asns.txt"))
CRAWLER_MARKERS = tuple(m.lower() for m in read_list("crawler_user_agents.txt"))
SPAM_DOMAINS = frozenset(d.lower() for d in read_list("referrer_spam.txt"))
# Words in the names of networks that may be hosting providers, worth a look.
HOSTING_WORDS = ("host", "server", "cloud", "data cent", "datacent", "vps", "colo")

# Rules whose inputs are stored with each visit (network, country, entry
# referrer), so they can be re-run later. The others need the request.
STORED_INPUT_REASONS = frozenset(
    {ExcludedReason.DATACENTER, ExcludedReason.COUNTRY, ExcludedReason.REFERRER_SPAM}
)


@dataclass(frozen=True)
class RequestFacts:
    user_agent: UserAgent
    raw_user_agent: str
    accept_language: str
    webdriver: bool
    country: str
    asn: int | None
    referrer_host: str = ""


def get_device_type(ua: UserAgent) -> DeviceType:
    """Device category from a parsed user agent."""
    browser_family = (ua.browser.family or "").strip().lower()
    device_family = (ua.device.family or ua.device.model or "").strip().lower()

    if ua.is_bot or browser_family == "googlebot" or device_family == "spider":
        return DeviceType.ROBOT
    if ua.is_mobile:
        return DeviceType.PHONE
    if ua.is_tablet:
        return DeviceType.TABLET
    if ua.is_pc:
        return DeviceType.DESKTOP
    return DeviceType.OTHER


def is_bot(facts: RequestFacts) -> bool:
    ua = facts.raw_user_agent.lower()
    return (
        not ua
        or get_device_type(facts.user_agent) is DeviceType.ROBOT
        or any(marker in ua for marker in CRAWLER_MARKERS)
    )


def is_headless(facts: RequestFacts) -> bool:
    ua = facts.raw_user_agent.lower()
    return (
        facts.webdriver
        or not facts.accept_language
        or any(marker in ua for marker in HEADLESS_MARKERS)
    )


def is_referrer_spam(host: str, domains: frozenset[str] = SPAM_DOMAINS) -> bool:
    """The host, or one of its parent domains, is a known spam domain."""
    labels = host.split(".")
    return any(".".join(labels[i:]) in domains for i in range(len(labels) - 1))


def looks_like_hosting(org: str) -> bool:
    """A network's name suggests a hosting provider. A hint for a person to
    check, never a rule: plenty of hosting providers have plain names."""
    org = org.lower()
    return any(word in org for word in HOSTING_WORDS)


@dataclass(frozen=True)
class InstanceRules:
    """What every project's reports leave out, on top of each project's own
    settings: the shipped lists, with what the instance's administrators
    added (Administration > Filtering rules)."""

    hosting: frozenset[int] = HOSTING_ASNS
    countries: frozenset[str] = frozenset()
    spam_domains: frozenset[str] = SPAM_DOMAINS


SHIPPED_RULES = InstanceRules()


async def instance_rules(db: AsyncSession) -> InstanceRules:
    """The instance's rules: the shipped lists and the administrators'."""
    return InstanceRules(
        hosting=HOSTING_ASNS | frozenset(await db.scalars(select(HostingNetwork.asn))),
        countries=frozenset(await db.scalars(select(BlockedCountry.code))),
        spam_domains=SPAM_DOMAINS
        | frozenset(await db.scalars(select(SpamReferrer.domain))),
    )


async def add_spam_referrer(db: AsyncSession, domain: str) -> None:
    """Add a domain to the instance's spam list, unless the list already
    covers it (the domain, or one of its parents)."""
    if not is_referrer_spam(domain, (await instance_rules(db)).spam_domains):
        db.add(SpamReferrer(domain=domain))


# A network's name as kept, for the lists.
MAX_NETWORK_NAME = 200


async def add_hosting_network(db: AsyncSession, asn: int, org: str) -> None:
    """Add a network to the instance's list, unless it's there already
    (shipped, or added before)."""
    added = select(HostingNetwork.id).where(HostingNetwork.asn == asn)
    if asn in HOSTING_ASNS or await db.scalar(added):
        return
    db.add(HostingNetwork(asn=asn, org=org.strip()[:MAX_NETWORK_NAME]))


@dataclass(frozen=True)
class ProjectRules:
    """A project's own rules, on top of the instance's: its hosting networks
    and blocked countries, parsed once rather than for every visit."""

    asns: frozenset[int] = frozenset()
    countries: frozenset[str] = frozenset()

    @classmethod
    def of(cls, project: Project) -> ProjectRules:
        return cls(
            frozenset(project.get_excluded_asns()),
            frozenset(project.get_blocked_countries()),
        )


def classify(
    facts: RequestFacts, own: ProjectRules, rules: InstanceRules
) -> ExcludedReason | None:
    if is_bot(facts):
        return ExcludedReason.BOT_UA
    if is_headless(facts):
        return ExcludedReason.HEADLESS
    return classify_stored(facts.asn, facts.country, facts.referrer_host, own, rules)


def classify_stored(
    asn: int | None,
    country: str,
    referrer_host: str,
    own: ProjectRules,
    rules: InstanceRules,
) -> ExcludedReason | None:
    """The rules whose inputs every visit keeps; see STORED_INPUT_REASONS.
    The instance's rules apply to every project; the project adds its own
    networks and countries."""
    if asn is not None and (asn in rules.hosting or asn in own.asns):
        return ExcludedReason.DATACENTER
    if country and (country in rules.countries or country in own.countries):
        return ExcludedReason.COUNTRY
    if referrer_host and is_referrer_spam(referrer_host, rules.spam_domains):
        return ExcludedReason.REFERRER_SPAM
    return None


def classify_imported(
    browser: str,
    country: str,
    referrer_host: str,
    own: ProjectRules,
    rules: InstanceRules,
) -> ExcludedReason | None:
    """A visit imported from another tool, which kept the browser's name,
    not the user agent nor the IP address: the user-agent lists judge the
    name, and no network applies."""
    name = browser.lower()
    if any(marker in name for marker in CRAWLER_MARKERS):
        return ExcludedReason.BOT_UA
    if any(marker in name for marker in HEADLESS_MARKERS):
        return ExcludedReason.HEADLESS
    return classify_stored(None, country, referrer_host, own, rules)
