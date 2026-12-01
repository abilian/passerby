"""Classification of visits we leave out of the reports."""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest
import user_agents

from passerby.filtering.models import ExcludedReason
from passerby.filtering.rules import (
    CRAWLER_MARKERS,
    HOSTING_ASNS,
    SHIPPED_RULES,
    InstanceRules,
    ProjectRules,
    RequestFacts,
    classify,
    classify_imported,
    classify_stored,
    looks_like_hosting,
)
from passerby.projects.models import Project
from passerby.web.ui import REASONS

FIREFOX = "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0"


def facts(user_agent: str = FIREFOX, **overrides: Any) -> RequestFacts:
    base = RequestFacts(
        user_agent=user_agents.parse(user_agent),
        raw_user_agent=user_agent,
        accept_language="fr-FR,fr;q=0.9",
        webdriver=False,
        country="FR",
        asn=3215,
    )
    return dataclasses.replace(base, **overrides)


PROJECT = Project(name="p", blocked_countries="", excluded_asns="")


def test_a_plain_browser_is_counted() -> None:
    assert classify(facts(), ProjectRules.of(PROJECT), SHIPPED_RULES) is None


@pytest.mark.parametrize(
    "user_agent",
    [
        "",
        "Googlebot/2.1 (+http://www.google.com/bot.html)",
        (
            "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; "
            "GPTBot/1.2; +https://openai.com/gptbot)"
        ),
    ],
)
def test_bots(user_agent: str) -> None:
    assert (
        classify(facts(user_agent), ProjectRules.of(PROJECT), SHIPPED_RULES)
        is ExcludedReason.BOT_UA
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"webdriver": True},
        {"accept_language": ""},
        {
            "raw_user_agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) HeadlessChrome/120.0.0.0 Safari/537.36"
        },
    ],
)
def test_headless(overrides: dict) -> None:
    assert (
        classify(facts(**overrides), ProjectRules.of(PROJECT), SHIPPED_RULES)
        is ExcludedReason.HEADLESS
    )


@pytest.mark.parametrize(
    "user_agent",
    [
        "Mozilla/5.0 (compatible; Bytespider; spider-feedback@bytedance.com)",
        "meta-externalagent/1.1 (+https://developers.facebook.com/docs/sharing/webmasters/crawler)",
        "python-requests/2.32.3",
        "curl/8.7.1",
        "Go-http-client/2.0",
    ],
)
def test_crawlers_the_ua_library_misses(user_agent: str) -> None:
    assert (
        classify(facts(user_agent), ProjectRules.of(PROJECT), SHIPPED_RULES)
        is ExcludedReason.BOT_UA
    )


@pytest.mark.parametrize("asn", [16509, 24940, 14061, 16276])
def test_datacenters(asn: int) -> None:
    assert (
        classify(facts(asn=asn), ProjectRules.of(PROJECT), SHIPPED_RULES)
        is ExcludedReason.DATACENTER
    )


@pytest.mark.parametrize("asn", [3215, 12322, 13335, None])
def test_residential_and_unknown_networks(asn: int | None) -> None:
    """Orange, Free, Cloudflare WARP, or no ASN database at all."""
    assert classify(facts(asn=asn), ProjectRules.of(PROJECT), SHIPPED_RULES) is None


def test_blocked_country() -> None:
    project = Project(name="p", blocked_countries="CN, RU", excluded_asns="")

    assert (
        classify(facts(country="RU"), ProjectRules.of(project), SHIPPED_RULES)
        is ExcludedReason.COUNTRY
    )
    assert (
        classify(facts(country="FR"), ProjectRules.of(project), SHIPPED_RULES) is None
    )
    assert classify(facts(country=""), ProjectRules.of(project), SHIPPED_RULES) is None


def test_first_matching_rule_wins() -> None:
    project = Project(name="p", blocked_countries="US", excluded_asns="")
    bot_in_a_datacenter = facts("curl/8.7.1", asn=16509, country="US")

    assert (
        classify(bot_in_a_datacenter, ProjectRules.of(project), SHIPPED_RULES)
        is ExcludedReason.BOT_UA
    )


@pytest.mark.parametrize(
    ("browser", "country", "reason"),
    [
        ("Firefox", "FR", None),
        ("HeadlessChrome", "FR", ExcludedReason.HEADLESS),
        ("aiohttp", "FR", ExcludedReason.BOT_UA),
        ("Firefox", "RU", ExcludedReason.COUNTRY),
    ],
)
def test_an_imported_visit_is_judged_on_its_browser_name(
    browser: str, country: str, reason: ExcludedReason | None
) -> None:
    project = Project(name="p", blocked_countries="RU", excluded_asns="")

    assert (
        classify_imported(browser, country, "", ProjectRules.of(project), SHIPPED_RULES)
        is reason
    )


def test_data_files_parse() -> None:
    assert 16509 in HOSTING_ASNS
    assert 13335 not in HOSTING_ASNS  # Cloudflare WARP carries real users
    assert all(marker == marker.lower() for marker in CRAWLER_MARKERS)


@pytest.mark.parametrize(
    ("host", "spam"),
    [
        ("0-0.fr", True),
        ("sub.0-0.fr", True),  # subdomains of a listed domain
        ("google.com", False),
        ("fr", False),
        ("", False),
    ],
)
def test_referrer_spam(host: str, spam: bool) -> None:
    reason = classify(
        facts(referrer_host=host), ProjectRules.of(PROJECT), SHIPPED_RULES
    )
    assert (reason is ExcludedReason.REFERRER_SPAM) is spam


def test_stored_input_rules_order() -> None:
    project = Project(name="p", blocked_countries="RU", excluded_asns="")
    assert (
        classify_stored(16509, "RU", "0-0.fr", ProjectRules.of(project), SHIPPED_RULES)
        is ExcludedReason.DATACENTER
    )
    assert (
        classify_stored(3215, "RU", "0-0.fr", ProjectRules.of(project), SHIPPED_RULES)
        is ExcludedReason.COUNTRY
    )
    assert classify_stored(
        None, "FR", "0-0.fr", ProjectRules.of(project), SHIPPED_RULES
    ) is (ExcludedReason.REFERRER_SPAM)
    assert (
        classify_stored(
            None, "FR", "google.com", ProjectRules.of(project), SHIPPED_RULES
        )
        is None
    )


def test_hosting_networks_beyond_the_shipped_list() -> None:
    """The instance's list comes with the call; a project adds its own."""
    flokinet = 200651
    project = Project(name="p", blocked_countries="", excluded_asns="200651, 56655")
    instance = InstanceRules(hosting=HOSTING_ASNS | {flokinet})

    assert (
        classify_stored(flokinet, "FR", "", ProjectRules.of(PROJECT), SHIPPED_RULES)
        is None
    )
    assert classify_stored(flokinet, "FR", "", ProjectRules.of(PROJECT), instance) is (
        ExcludedReason.DATACENTER
    )
    assert classify_stored(
        56655, "FR", "", ProjectRules.of(project), SHIPPED_RULES
    ) is (ExcludedReason.DATACENTER)
    assert (
        classify_stored(None, "FR", "", ProjectRules.of(project), SHIPPED_RULES) is None
    )


@pytest.mark.parametrize(
    ("org", "hint"),
    [
        ("Hetzner Online GmbH", False),  # shipped, and a plain name
        ("OVH Hosting", True),
        ("Contabo GmbH", False),
        ("Scaleway Cloud", True),
        ("M247 Europe SRL Data Center", True),
        ("Orange", False),
    ],
)
def test_names_that_suggest_hosting(org: str, hint: bool) -> None:
    assert looks_like_hosting(org) is hint


def test_the_instances_countries_and_spam_domains() -> None:
    """Blocked for every project, on top of each project's own."""
    rules = InstanceRules(
        countries=frozenset({"CN"}), spam_domains=frozenset({"x.org"})
    )

    assert (
        classify_stored(None, "CN", "", ProjectRules.of(PROJECT), rules)
        is ExcludedReason.COUNTRY
    )
    assert (
        classify_stored(None, "CN", "", ProjectRules.of(PROJECT), SHIPPED_RULES) is None
    )
    assert classify_stored(None, "FR", "a.x.org", ProjectRules.of(PROJECT), rules) is (
        ExcludedReason.REFERRER_SPAM
    )
    assert (
        classify_stored(None, "FR", "x.org.fr", ProjectRules.of(PROJECT), rules) is None
    )


def test_every_reason_is_explained() -> None:
    """The filtering page names each reason in plain words."""
    assert set(REASONS) == set(ExcludedReason)
