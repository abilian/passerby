"""What a report is narrowed to: a site, a page, a referrer, a country, a
device, a browser or its version, a system or its version, a screen size,
a language, or an event."""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import TYPE_CHECKING, Any

from sqlalchemy import exists, func, select

from passerby.projects.models import Site
from passerby.reporting.models import PREFIX_MARK
from passerby.tracking.models import Event, EventType, Visit

if TYPE_CHECKING:
    from collections.abc import Mapping

    from sqlalchemy.sql import ColumnElement


# The referrer filter's value for every AI assistant's referrals at once,
# and their hosts: those people follow a link from, after asking. Kept as
# referrer_host is, without www.
AI_ASSISTANTS = "AI assistants"
AI_ASSISTANT_HOSTS = frozenset(
    {
        "chatgpt.com",
        "chat.openai.com",
        "perplexity.ai",
        "claude.ai",
        "gemini.google.com",
        "copilot.microsoft.com",
        "chat.mistral.ai",
        "chat.deepseek.com",
        "grok.com",
        "meta.ai",
        "you.com",
        "phind.com",
    }
)


@dataclass(frozen=True)
class Filters:
    """What a report is narrowed to. Empty fields don't filter.

    Page-level filters (site, page, referrer) keep the matching page views,
    and the visits that include one. A page ending with `*` is a prefix:
    /docs/* keeps the page views under /docs/. Visitor-level filters (those of
    VISIT_FILTERS, and event: the visits that sent that custom event) keep
    the matching visits and their page views.
    """

    site: str = ""
    page: str = ""
    referrer: str = ""
    country: str = ""
    device: str = ""
    browser: str = ""
    browser_version: str = ""  # "Firefox 131"
    os: str = ""
    os_version: str = ""  # "Android 14"
    screen: str = ""  # a class: phone, tablet, laptop, desktop
    language: str = ""  # "fr"
    event: str = ""

    @classmethod
    def from_query(cls, params: Mapping[str, str]) -> Filters:
        return cls(**{name: params.get(name, "") for name in FILTER_NAMES})

    def active(self) -> dict[str, str]:
        """The filters in use, by query parameter name."""
        return {name: value for name in FILTER_NAMES if (value := getattr(self, name))}

    def event_conditions(self) -> list[Any]:
        conditions: list[ColumnElement[bool]] = []
        if self.site:
            # One site per project with that hostname: the query's project's.
            sites = select(Site.id).where(Site.hostname == self.site)
            conditions.append(Event.site_id.in_(sites))
        if self.page:
            conditions.append(page_matches(self.page))
        if self.referrer == AI_ASSISTANTS:
            conditions.append(Event.referrer_host.in_(AI_ASSISTANT_HOSTS))
        elif self.referrer:
            conditions.append(Event.referrer_host == self.referrer)
        return conditions

    def visit_conditions(self) -> list[Any]:
        conditions: list[ColumnElement[bool]] = [
            column == value
            for name, column in VISIT_FILTERS.items()
            if (value := getattr(self, name))
        ]
        if self.event:
            # Correlated, so the visit's own events are looked up by its id.
            conditions.append(
                exists().where(
                    Event.visit_id == Visit.id,
                    Event.type == EventType.CUSTOM,
                    Event.name == self.event,
                )
            )
        return conditions


# A browser, or a system, and its major version: "Firefox 131".
BROWSER_VERSION = Visit.browser + " " + Visit.browser_version
OS_VERSION = Visit.os + " " + Visit.os_version
# The visitor-level filters, and the visit column each matches.
VISIT_FILTERS: dict[str, Any] = {
    "country": Visit.country,
    "device": Visit.device_type,
    "browser": Visit.browser,
    "browser_version": BROWSER_VERSION,
    "os": Visit.os,
    "os_version": OS_VERSION,
    "screen": Visit.screen,
    "language": Visit.language,
}


def page_matches(page: str) -> ColumnElement[bool]:
    """A page view of this path, or under this prefix (/docs/*). Compared
    as a string, case included, on both databases: LIKE ignores case on
    SQLite."""
    if page.endswith(PREFIX_MARK):
        prefix = page.removesuffix(PREFIX_MARK)
        return func.substr(Event.path, 1, len(prefix)) == prefix
    return Event.path == page


FILTER_NAMES = [field.name for field in fields(Filters)]


NO_FILTERS = Filters()
