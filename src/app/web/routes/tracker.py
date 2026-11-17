"""Public tracking endpoints: the script, the hit receiver, the pixel."""

from __future__ import annotations

import base64
import json
import logging
import math
import re
from typing import TYPE_CHECKING, Any

from dishka.integrations.litestar import FromDishka, inject
from litestar import Controller, Request, Response, get, post
from litestar.datastructures import ResponseHeader
from litestar.middleware.rate_limit import RateLimitConfig
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: TC002 - Dishka

from app.config import Settings  # noqa: TC001 - Dishka
from app.db import utcnow
from app.housekeeping.retention import purge
from app.tracking.geoip import GeoIP  # noqa: TC001 - Dishka
from app.tracking.ingest import (
    SCREEN_CLASSES,
    Hit,
    Ingestor,
    Outcome,
    PageMeasures,
    is_dnt_enabled,
)
from app.web.security import client_key, get_client_ip
from app.web.static_files import StaticFile

if TYPE_CHECKING:
    from datetime import datetime

log = logging.getLogger(__name__)

# An hour of caching: tracker updates reach browsers within the hour.
TRACKER_JS = StaticFile.load("t.js", "application/javascript", max_age=3600)

# 1x1 transparent GIF
PIXEL_GIF = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")

MAX_BODY_BYTES = 8192
# A page taking longer to load than this is a measuring error, not a page.
MAX_LOAD_TIME_MS = 10 * 60 * 1000
# A custom event's name and properties, as kept: a few short strings. More
# would be a log, not an analytics event (and a place for personal data).
# The Core Web Vitals kept: a minute, at most, for LCP and INP; CLS has no
# unit, and past 10 the page is unusable anyway.
MAX_VITAL_MS = 60 * 1000
MAX_CLS = 10.0
# A language's first subtag (ISO 639): "fr", "en", "haw".
LANGUAGE = re.compile(r"[a-z]{2,3}")
MAX_EVENT_NAME = 64
MAX_PROPERTIES = 10
MAX_PROPERTY_KEY = 32
MAX_PROPERTY_VALUE = 128

# One address's hits: a visitor sends a page view and 4 heartbeats a minute,
# and an office behind one address has many visitors. Enough to stop a
# flood, not a busy NAT.
HIT_RATE_LIMIT = RateLimitConfig(
    rate_limit=("minute", 600), identifier_for_request=client_key, store="hits"
)


def parse_body(raw: bytes) -> dict[str, Any] | None:
    """The tracker's JSON payload, or None if it isn't one. (Litestar
    refuses bodies over MAX_BODY_BYTES before they are read.)"""
    try:
        body = json.loads(raw)
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def _str(body: dict[str, Any], key: str) -> str:
    value = body.get(key)
    return value if isinstance(value, str) else ""


def event_properties(value: object) -> dict[str, str]:
    """A custom event's properties, as strings, within the limits above.
    Values other than strings, numbers and booleans are dropped."""
    if not isinstance(value, dict):
        return {}
    properties: dict[str, str] = {}
    for key, raw in value.items():
        if len(properties) == MAX_PROPERTIES:
            break
        if isinstance(raw, bool):  # before int: a bool is one
            text = "true" if raw else "false"
        elif isinstance(raw, int | float):
            text = str(raw)
        elif isinstance(raw, str):
            text = raw.strip()
        else:
            continue
        name = str(key).strip()[:MAX_PROPERTY_KEY]
        if name and text:
            properties[name] = text[:MAX_PROPERTY_VALUE]
    return properties


def parse_number(value: object, maximum: float) -> float | None:
    """A measure the tracker sent, if plausible: a finite number from 0 to
    `maximum`. JSON booleans are ints to Python, and `Infinity` parses:
    either would skew the averages."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) and 0 <= value <= maximum else None


def parse_load_time(value: object) -> float | None:
    """The page's load time in milliseconds: none for 0, which the browser
    gives before the page has loaded."""
    return parse_number(value, MAX_LOAD_TIME_MS) or None


def parse_measures(body: dict[str, Any]) -> PageMeasures:
    """What a heartbeat measured: the deepest scroll, a whole percentage,
    and the Core Web Vitals so far."""
    scroll = parse_number(body.get("scroll"), 100)
    return PageMeasures(
        scroll=round(scroll) if scroll is not None else None,
        lcp_ms=parse_number(body.get("lcp"), MAX_VITAL_MS) or None,
        inp_ms=parse_number(body.get("inp"), MAX_VITAL_MS),
        cls=parse_number(body.get("cls"), MAX_CLS),
    )


def parse_language(value: object) -> str:
    """The first subtag of a browser's language ("fr" from "fr-CA"), or ""."""
    if not isinstance(value, str):
        return ""
    first = value.split("-", 1)[0].strip().lower()
    return first if LANGUAGE.fullmatch(first) else ""


def build_hit(request: Request, body: dict[str, Any], origin: str | None) -> Hit:
    """A Hit from the request headers and the tracker's payload. `origin` is
    None for the pixel: images load without an Origin header."""
    event_name = _str(body, "event").strip()[:MAX_EVENT_NAME]
    return Hit(
        url=_str(body, "url"),
        referrer=_str(body, "referrer"),
        load_time=parse_load_time(body.get("loadTime")),
        webdriver=body.get("webdriver") is True,
        event_id=_str(body, "eventId"),
        ip=get_client_ip(request),
        user_agent=request.headers.get("user-agent", ""),
        accept_language=request.headers.get("accept-language", ""),
        origin=origin,
        dnt=is_dnt_enabled(request.headers),
        optout_shown=body.get("optOutShown") is True,
        event_name=event_name,
        properties=event_properties(body.get("props")) if event_name else {},
        screen=screen if (screen := _str(body, "screen")) in SCREEN_CLASSES else "",
        language=parse_language(body.get("language")),
        not_found=body.get("notFound") is True,
        page=parse_measures(body),
    )


async def record(ingestor: Ingestor, hit: Hit, now: datetime) -> Outcome:
    """Record a hit. The day's first also runs the daily housekeeping, which
    tracking leaves to its callers."""
    outcome = await ingestor.record(hit, now)
    if ingestor.new_day:
        await purge(ingestor.db, now, ingestor.settings.excluded_retention_days)
    return outcome


class TrackerController(Controller):
    """Anyone can send hits, so the responses never tell whether a hit
    was recorded."""

    path = ""
    include_in_schema = False

    @get("/t.js")
    async def script(self, request: Request) -> Response[bytes]:
        return TRACKER_JS.response(request)

    # Hits come from the sites we measure: a CORS header lets the tracker's
    # fetch() succeed there (it reads nothing back; the request is "simple").
    @post(
        "/t",
        status_code=204,
        response_headers=[
            ResponseHeader(name="Access-Control-Allow-Origin", value="*")
        ],
        request_max_body_size=MAX_BODY_BYTES,
        middleware=[HIT_RATE_LIMIT.middleware],
    )
    @inject
    async def receive(
        self,
        request: Request,
        db: FromDishka[AsyncSession],
        settings: FromDishka[Settings],
        geoip: FromDishka[GeoIP],
    ) -> None:
        # The tracker sends JSON as text/plain to avoid a CORS preflight,
        # so the body is parsed here rather than by Litestar.
        body = parse_body(await request.body())
        if body is None:
            return
        hit = build_hit(request, body, request.headers.get("origin", ""))
        outcome = await record(Ingestor(db, settings, geoip), hit, utcnow())
        log.debug("Hit %s", outcome.value)

    @get("/t.gif", middleware=[HIT_RATE_LIMIT.middleware])
    @inject
    async def pixel(
        self,
        request: Request,
        db: FromDishka[AsyncSession],
        settings: FromDishka[Settings],
        geoip: FromDishka[GeoIP],
    ) -> Response[bytes]:
        """No-JS fallback. Browsers usually send only the page's origin as
        Referer to another site, so most of these hits land on "/"."""
        referer = request.headers.get("referer", "")
        if referer:
            hit = build_hit(request, {"url": referer}, origin=None)
            await record(Ingestor(db, settings, geoip), hit, utcnow())
        return Response(
            PIXEL_GIF, media_type="image/gif", headers={"cache-control": "no-store"}
        )
