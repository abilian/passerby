"""What the pages' forms share: how they are read, the parsers that check
their fields, the limit on password attempts, and the range picker."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Annotated, Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pycountry
from litestar.datastructures import MutableScopeHeaders
from litestar.enums import RequestEncodingType
from litestar.middleware.rate_limit import RateLimitConfig
from litestar.params import Body, CookieParameter, QueryParameter

from passerby.projects.models import (
    MAX_LABEL,
    Project,
    host_of,
    is_trackable_hostname,
    normalize_hostname,
    parse_network_list,
    parse_pattern,
)
from passerby.reporting.filters import NO_FILTERS, Filters
from passerby.reporting.periods import (
    CALENDAR_RANGES,
    COMPARES,
    ROLLING_RANGES,
    Compare,
    RangeChoice,
)
from passerby.web.security import account_key, client_key

if TYPE_CHECKING:
    from collections.abc import Iterable

    from litestar.types import Message, Scope

FormBody = Body(media_type=RequestEncodingType.URL_ENCODED)
RangeKey = Annotated[str, QueryParameter(name="range")]
# The range last chosen, so that it holds from one project or page to the
# next: set by remember_range, read where the address names none. Custom
# dates aren't kept.
RANGE_COOKIE = "range"
RememberedRange = Annotated[str, CookieParameter(name=RANGE_COOKIE)]
# What reports compare with, kept the same way (?compare=year).
COMPARE_COOKIE = "compare"
RememberedCompare = Annotated[str, CookieParameter(name=COMPARE_COOKIE)]
# A year: a choice of display, kept as long as it isn't changed.
RANGE_COOKIE_AGE = 365 * 24 * 3600
# What the reports say they compare with.
COMPARED_WITH: dict[Compare, str] = {
    "previous": "the period before",
    "year": "a year earlier",
    "none": "nothing",
}


def chosen_compare(asked: str, remembered: str) -> Compare:
    """What a report compares with: as asked (?compare=…), else as last
    chosen, else the period before."""
    for key in COMPARES:
        if key == (asked or remembered):
            return key
    return "previous"


async def remember_range(message: Message, scope: Scope) -> None:
    """A `before_send` hook: a page asked for with a preset range (?range=7d),
    or a comparison (?compare=year), keeps it in a cookie, which the pages
    asked for without one then use."""
    if message["type"] != "http.response.start" or scope["type"] != "http":
        return
    query = parse_qs(scope["query_string"].decode("latin-1"))
    chosen_range = query.get("range", [""])[-1]
    asked_compare = query.get("compare", [""])[-1]
    for name, chosen, valid in (
        (RANGE_COOKIE, chosen_range, {*ROLLING_RANGES, *CALENDAR_RANGES}),
        (COMPARE_COOKIE, asked_compare, set(COMPARES)),
    ):
        if chosen in valid:
            MutableScopeHeaders.from_message(message).add(
                "set-cookie",
                f"{name}={chosen}; Path=/; Max-Age={RANGE_COOKIE_AGE}; "
                "SameSite=Lax; HttpOnly",
            )


# Password attempts (signing in, changing it, opening a share link): 10 a
# minute per address.
PASSWORD_ATTEMPTS = RateLimitConfig(
    rate_limit=("minute", 10), identifier_for_request=client_key, store="passwords"
)
# Invitations to an organization: each may send a mail. Per account, which
# changes addresses more slowly than a client may.
INVITATIONS = RateLimitConfig(
    rate_limit=("hour", 30), identifier_for_request=account_key, store="invitations"
)


def project_page(project: Project, next_page: str) -> str:
    """The page of the project a form came from (its `next` field), or the
    project's report: a form's target is no open redirect."""
    report = f"/projects/{project.id}/"
    return next_page if next_page.startswith(report) else report


class FormError(ValueError):
    """Invalid form input; the message is shown next to the form."""


def parse_patterns(text: str) -> list[str]:
    patterns = []
    for line in text.replace(",", "\n").splitlines():
        if line.strip():
            try:
                patterns.append(parse_pattern(line))
            except ValueError as e:
                raise FormError(str(e)) from e
    if not patterns:
        msg = "Enter at least one hostname or *.domain pattern."
        raise FormError(msg)
    return sorted(set(patterns))


MAX_EMBED_SITES = 10


def parse_origins(text: str) -> str:
    """The sites a share link may be framed on, one per line or space or
    comma apart, as frame-ancestors reads them: "https://a.com
    https://b.com". Sites only: an address with a path, a query or a user
    in it is refused, so that the settings show what browsers will allow."""
    origins = []
    for word in text.replace(",", " ").split():
        origin = None
        try:
            url = urlsplit(word.lower())
            if (
                url.scheme in {"https", "http"}
                and url.hostname
                and url.path in {"", "/"}
                and not (url.query or url.fragment or url.username)
                and (url.port is None or url.port > 0)  # raises if not a number
            ):
                origin = f"{url.scheme}://{url.netloc}"
        except ValueError:
            pass
        if origin is None:
            msg = f"Not a site: {word!r}. Write it as https://intranet.example.com."
            raise FormError(msg)
        origins.append(origin)
    origins = sorted(set(origins))
    if len(origins) > MAX_EMBED_SITES:
        msg = f"At most {MAX_EMBED_SITES} sites."
        raise FormError(msg)
    return " ".join(origins)


def parse_country_codes(text: str) -> list[str]:
    """Comma-separated ISO country codes, checked: ["CN", "RU"]."""
    codes = [c.strip().upper() for c in text.split(",") if c.strip()]
    for code in codes:
        if pycountry.countries.get(alpha_2=code) is None:
            msg = f"Unknown country code: {code!r} (use ISO codes like FR, US)."
            raise FormError(msg)
    return codes


def parse_countries(text: str) -> str:
    return ", ".join(parse_country_codes(text))


# Enough for a site's back office and previews; longer is a mistake.
MAX_IGNORED_PATHS = 50
MAX_IGNORED_PATH = 200


def parse_paths(text: str) -> str:
    """Paths to ignore, comma-separated or one per line; `*` matches
    anything. A whole address is cut to its path."""
    paths = []
    for item in re.split(r"[,\s]+", text.strip()):
        if not item:
            continue
        path = urlsplit(item).path if "://" in item else item
        if not path.startswith("/") or len(path) > MAX_IGNORED_PATH:
            msg = f"Not a path: {item!r} (write it like /preview/*)."
            raise FormError(msg)
        paths.append(path)
    if len(paths) > MAX_IGNORED_PATHS:
        msg = f"{MAX_IGNORED_PATHS} paths at most."
        raise FormError(msg)
    return ", ".join(dict.fromkeys(paths))


def parse_domain(text: str) -> str:
    """A domain, from what someone pastes: `aocr.org`, `www.aocr.org` or a
    whole URL."""
    text = text.strip()
    host = host_of(text) if "://" in text else text
    domain = normalize_hostname(host)
    if "." not in domain or not is_trackable_hostname(domain):
        msg = f"Not a domain: {text!r} (write it like example.com)."
        raise FormError(msg)
    return domain


def parse_asn(text: str) -> int:
    """An AS number, written 64496 or AS64496."""
    digits = text.strip().upper().removeprefix("AS")
    if not (digits.isascii() and digits.isdigit()) or int(digits) == 0:
        msg = f"Not a network number: {text.strip()!r} (write 64496 or AS64496)."
        raise FormError(msg)
    return int(digits)


def parse_asns(text: str) -> str:
    asns = {parse_asn(item) for item in text.split(",") if item.strip()}
    return ", ".join(str(asn) for asn in sorted(asns))


MAX_LABELS = 10


def parse_labels(texts: Iterable[str], in_use: Iterable[str]) -> list[str]:
    """A project's labels, from names or comma-separated names. Names that
    differ by case are one label, spelled as it already is where it's
    `in_use`, else as first given."""
    spelling = {name.casefold(): name for name in in_use}
    labels: dict[str, str] = {}
    for item in ",".join(texts).split(","):
        name = " ".join(item.split())
        if len(name) > MAX_LABEL:
            msg = f"A label has {MAX_LABEL} characters at most."
            raise FormError(msg)
        if name:
            key = name.casefold()
            labels.setdefault(key, spelling.get(key, name))
    if len(labels) > MAX_LABELS:
        msg = f"A project has {MAX_LABELS} labels at most."
        raise FormError(msg)
    return sorted(labels.values(), key=str.casefold)


def parse_retention(text: str) -> int | None:
    """Days to keep visits; empty keeps them forever."""
    if not text.strip():
        return None
    try:
        days = int(text)
    except ValueError:
        days = 0
    if days < 1:
        msg = "Retention must be a number of days, or empty to keep everything."
        raise FormError(msg)
    return days


# Project.webhook_url's length.
MAX_WEBHOOK_URL = 500


def parse_webhook(text: str) -> str:
    """A webhook's address, http or https; empty for none."""
    msg = "A webhook is an http or https address, such as Slack or Mattermost give."
    url = text.strip()
    if not url:
        return ""
    try:
        parsed = httpx.URL(url)  # as the worker will request it
    except httpx.InvalidURL as e:
        raise FormError(msg) from e
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.host
        or len(url) > MAX_WEBHOOK_URL
    ):
        raise FormError(msg)
    return url


def parse_networks(text: str) -> str:
    try:
        parse_network_list(text)
    except ValueError as e:
        msg = f"Invalid IP network list: {e}"
        raise FormError(msg) from e
    return text.strip()


LIVE_MARGIN = timedelta(minutes=1)
RANGE_CHOICES = [
    *((key, label) for key, (label, _) in ROLLING_RANGES.items()),
    *CALENDAR_RANGES.items(),
]


def range_context(
    choice: RangeChoice,
    now: datetime,
    start: str,
    end: str,
    filters: Filters = NO_FILTERS,
    **kept: str,
) -> dict[str, Any]:
    """What the range picker and the filter links need.

    `url_with(name=value, …)` is this page's query string with some
    parameters changed; None removes one. `kept` are other parameters the
    page's links carry along (the overview's sort order).
    """
    params = {"range": choice.key, **filters.active(), **kept}
    if choice.key == "custom":
        params |= {"start": start, "end": end}

    def url_with(**changes: str | None) -> str:
        merged = {**params, **changes}
        return "?" + urlencode({k: v for k, v in merged.items() if v})

    return {
        "range": choice,
        # The period runs to now: its last hour or day is still filling up.
        "live": choice.period.end >= now - LIVE_MARGIN,
        "range_choices": RANGE_CHOICES,
        "start": start,
        "end": end,
        "filters": filters,
        "url_with": url_with,
        # what the custom-dates form carries along, as hidden fields
        "kept_params": {k: v for k, v in {**filters.active(), **kept}.items() if v},
    }
