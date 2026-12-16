"""Formatting and drawing helpers for the templates (Jinja globals).

Shared with the mockups (`mockups/build.py`), so the design and the app render
the same markup. Class names are always written whole, never built from a
fragment: the design system's linter can only check names it can read in full.
"""

from __future__ import annotations

import calendar
import json
import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from functools import cache, cached_property
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar
from urllib.parse import urlencode

import pycountry
from markupsafe import Markup

from passerby.filtering.models import ExcludedReason
from passerby.reporting.filters import AI_ASSISTANTS
from passerby.reporting.models import MAX_NOTE
from passerby.reporting.stats import MIN_VISITS
from passerby.text import duration, lasted, num, when

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from uuid import UUID

    from neozen.storage.sqlalchemy.models import Organization

    from passerby.projects.models import Project

STATIC_DIR = Path(__file__).parent / "static"
STATIC_URL = "/static"


# A project's page, and the part of it the menu names: its report (tables in
# full included), visits, filtering or settings.
PROJECT_PAGE = re.compile(
    r"/projects/(?P<id>[0-9a-f-]{36})/((live|visits|filtering|settings)/)?"
)


# The most projects a menu section lists, so that the menu fits on a screen
# without scrolling: past it, the starred ones, the latest starred first.
MENU_PROJECTS = 6


# The panel of the projects the menu leaves out (its id in the page), and
# the menu's entry that opens it: app.js finds the one from the other.
MORE_PANEL = "more-projects"
MORE_PROJECTS = {"href": f"#{MORE_PANEL}", "label": "More projects", "icon": "dots"}


OVERVIEW = "/dashboard/"


def label_url(name: str) -> str:
    """The overview of a label's projects."""
    return f"{OVERVIEW}?{urlencode({'label': name})}"


def entries(projects: list[Project]) -> list[dict[str, str]]:
    """Projects as menu entries: a favicon stands for each, or its initial."""
    return [
        {
            "href": f"/projects/{p.id}/",
            "label": p.name,
            "image": f"/projects/{p.id}/icon/{p.icon_version}"
            if p.icon_version
            else "",
        }
        for p in projects
    ]


@dataclass(frozen=True)
class Sidebar:
    """What every signed-in page's frame shows: in the menu, the active
    projects the user sets up, and apart, the archived ones and those they
    only read; on the top bar's bell, how many things need their look."""

    projects: list[Project]
    is_staff: bool
    archived: list[Project]
    is_superuser: bool = False
    shared: list[Project] = field(default_factory=list)
    attention: int = 0
    # The starred projects' ids, the latest starred first.
    stars: list[UUID] = field(default_factory=list)
    # The labels of the projects they set up, by project id.
    labels: dict[UUID, list[str]] = field(default_factory=dict)
    # Those they belong to, by name.
    organizations: list[Organization] = field(default_factory=list)
    more_panel: ClassVar[str] = MORE_PANEL

    @property
    def by_organization(self) -> bool:
        """Whether the pages tell organizations apart: for someone who
        belongs to one, they don't mention any."""
        return len(self.organizations) > 1

    def labels_of(self, project: Project) -> list[str]:
        """A project's labels, by name; none for one that isn't theirs."""
        return sorted(self.labels.get(project.id, []), key=str.casefold)

    def label_names(self, projects: Iterable[Project]) -> list[str]:
        """The labels these projects have, by name, each once."""
        names = {name.casefold(): name for p in projects for name in self.labels_of(p)}
        return [names[key] for key in sorted(names)]

    def label_named(self, text: str) -> str:
        """A label as it is spelled, from its name in any case; the text
        itself when no project has it."""
        every = self.label_names([*self.projects, *self.archived])
        return next((n for n in every if n.casefold() == text.casefold()), text)

    def labelled(self, projects: Iterable[Project], label: str) -> list[Project]:
        """Those of the projects that have the label."""
        key = label.casefold()
        return [p for p in projects if key in {n.casefold() for n in self.labels_of(p)}]

    def shown(self, projects: list[Project]) -> list[Project]:
        """The projects a menu section lists: all of them up to
        `MENU_PROJECTS`; past it, the starred ones only, the latest starred
        (or the first ones, with none starred)."""
        if len(projects) <= MENU_PROJECTS:
            return projects
        starred = [p for p in projects if p.id in self.stars]
        if not starred:
            return projects[:MENU_PROJECTS]
        latest = sorted(starred, key=lambda p: self.stars.index(p.id))
        keep = set(latest[:MENU_PROJECTS])
        return [p for p in projects if p in keep]

    @cached_property
    def more(self) -> list[dict[str, str]]:
        """The projects the menu leaves out, theirs then those shared with
        them: the "More projects" panel lists them."""
        hidden: list[Project] = []
        for projects in (self.projects, self.shared):
            kept = self.shown(projects)
            hidden += [p for p in projects if p not in kept]
        return entries(hidden)

    def nav(self, path: str) -> list[dict[str, Any]]:
        """The menu, as the design system's nav macro takes it, on the page
        at `path`: the overview, and that of each label; on one of the
        user's own projects, the project's pages first. A project's favicon stands for it; one without shows its
        initial when folded. Past `MENU_PROJECTS`, a section lists some
        projects only (`shown`), and "More projects" opens a panel of the
        others (`more`, in the page's MORE_PANEL); the overview lists
        them all, and the archived ones."""
        groups: list[dict[str, Any]] = [
            {
                "section": None,
                "items": [
                    {
                        "href": OVERVIEW,
                        "label": "Overview",
                        "icon": "layout-dashboard",
                    },
                    *(
                        {"href": label_url(name), "label": name, "icon": "tag"}
                        for name in self.label_names(self.projects)
                    ),
                ],
            },
        ]
        # Someone who belongs to one needn't know it is an organization.
        if self.organizations and not self.by_organization:
            groups[0]["items"].append(members_page(self.organizations[0], "Members"))
        match = PROJECT_PAGE.match(path)
        own = {str(p.id): p for p in (*self.projects, *self.archived)}
        if match and (project := own.get(match["id"])):
            groups.append({"section": project.name, "items": project_pages(project)})
        more = [MORE_PROJECTS] if self.more else []
        groups.append(
            {
                "section": "Projects",
                "items": [*entries(self.shown(self.projects)), *more],
            }
        )
        if self.shared:
            groups.append(
                {
                    "section": "Shared with you",
                    "items": entries(self.shown(self.shared)),
                }
            )
        if self.by_organization:
            groups.append(
                {
                    "section": "Organizations",
                    "items": [members_page(o, o.name) for o in self.organizations],
                }
            )
        if self.is_staff:
            admin = [
                {
                    "href": "/projects/unclaimed/",
                    "label": "Unclaimed hostnames",
                    "icon": "inbox",
                }
            ]
            if self.is_superuser:
                admin += [
                    {"href": "/admin/users/", "label": "Users", "icon": "users"},
                    {
                        "href": "/admin/rules/",
                        "label": "Filtering rules",
                        "icon": "filter",
                    },
                ]
            admin.append(
                {
                    "href": "/admin/health/",
                    "label": "Instance health",
                    "icon": "heartbeat",
                }
            )
            groups.append({"section": "Administration", "items": admin})
        return groups

    def current(self, path: str, label: str = "") -> str:
        """The menu entry a page belongs to: a project's pages, the project;
        the overview of a label (`?label=`), the label; what a form on an
        organization's members answers, the organization."""
        if path.startswith("/members/"):
            return "/".join(path.split("/")[:3]) + "/"
        if path == OVERVIEW and label.strip():
            return label_url(self.label_named(label.strip()))
        match = PROJECT_PAGE.match(path)
        return match.group(0) if match else path


def members_page(organization: Organization, label: str) -> dict[str, str]:
    """The menu entry of an organization's members."""
    return {"href": f"/members/{organization.id}/", "label": label, "icon": "users"}


def project_pages(project: Project) -> list[dict[str, str]]:
    """A project's pages, as those who set it up reach them from the menu; no
    visit log in consent-exempt mode."""
    base = f"/projects/{project.id}/"
    pages = [
        ("", "Report", "chart-bar"),
        ("live/", "Live", "heartbeat"),
        *([] if project.consent_exempt else [("visits/", "Visits", "list-check")]),
        ("filtering/", "Excluded traffic", "filter"),
        ("settings/", "Settings", "settings"),
    ]
    return [
        {"href": base + page, "label": label, "icon": icon}
        for page, label, icon in pages
    ]


TONES = {
    "brand": "abl-tone-brand",
    "success": "abl-tone-success",
    "warning": "abl-tone-warning",
    "danger": "abl-tone-danger",
    "info": "abl-tone-info",
    "neutral": "abl-tone-neutral",
}

# A change below this, or on fewer visits than this, stays grey: +40% of 5
# visits is not news.
NOTABLE_PCT = 5
NOTABLE_COUNT = 20
NOTABLE_POINTS = 2


def _change_span(tone: str, title: str, text: str) -> Markup:
    return Markup('<span class="abl-change {}" title="{}">{}</span>').format(
        TONES[tone], title, text
    )


def change(
    current: float | None, previous: float | None, *, up_is_good: bool = True
) -> Markup:
    """A change, coloured by good or bad rather than by direction; none
    when either figure is held back (None)."""
    if current is None or previous is None:
        return Markup("")
    if not previous:
        if not current:
            return Markup("")  # nothing either way: nothing to say
        return _change_span("neutral", "Nothing in the previous period", "new")
    pct = (current - previous) * 100 / previous
    tone = "neutral"
    if abs(pct) >= NOTABLE_PCT and max(current, previous) >= NOTABLE_COUNT:
        tone = "success" if (pct > 0) == up_is_good else "danger"
    arrow = "↑" if pct > 0 else "↓" if pct < 0 else ""
    return _change_span(
        tone, f"Compared period: {num(previous)}", f"{arrow} {abs(pct):.0f}%".strip()
    )


def points_change(
    current: float | None, previous: float | None, *, up_is_good: bool
) -> Markup:
    """A change in percentage points, for rates (bounce rate)."""
    if current is None or previous is None:
        return Markup("")
    delta = current - previous
    tone = "neutral"
    if abs(delta) >= NOTABLE_POINTS:
        tone = "success" if (delta > 0) == up_is_good else "danger"
    arrow = "↑" if delta > 0 else "↓" if delta < 0 else ""
    return _change_span(
        tone,
        f"Compared period: {previous:.0f}%",
        f"{arrow} {abs(delta):.0f} pts".strip(),
    )


def spark(
    values: Sequence[float], previous: Sequence[float] = (), label: str = ""
) -> Markup:
    """A trend small enough for a table cell: the period's line over its
    area, the compared period's dashed under it, on one scale. An SVG of
    fixed size, whatever the number of points: an hour's 24, a quarter's 91."""
    width, height = 100, 24
    top = max([*values, *previous], default=0) or 1

    def points(series: Sequence[float]) -> str:
        series = [*series] * 2 if len(series) == 1 else series  # a level line
        step = width / max(len(series) - 1, 1)
        return " ".join(
            f"{i * step:.1f},{height - v / top * (height - 1):.1f}"
            for i, v in enumerate(series)
        )

    line = Markup(
        '<polyline points="{}" fill="none" stroke="currentColor" '
        'stroke-width="{}" stroke-dasharray="{}" vector-effect="non-scaling-stroke"/>'
    )
    ghost = line.format(points(previous), 1, "2 2") if previous else ""
    now = points(values) if values else ""
    aria = (
        Markup('role="img" aria-label="{}"').format(label)
        if label
        else Markup('aria-hidden="true"')
    )
    return Markup(
        '<svg class="aa-spark" viewBox="0 0 {w} {h}" width="{w}" height="{h}" '
        'preserveAspectRatio="none" {aria}><g class="abl-muted">{ghost}</g>'
        '<g class="abl-toned abl-tone-info">{area}{line}</g></svg>'
    ).format(
        w=width,
        h=height,
        aria=aria,
        ghost=ghost,
        area=Markup(
            '<polygon points="0,{h} {now} {w},{h}" fill="currentColor" '
            'fill-opacity=".12"/>'
        ).format(h=height, now=now, w=width)
        if now
        else "",
        line=line.format(now, 1.5, "none") if now else "",
    )


NICE_STEPS = (1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10)


def nice_step(value: float) -> float:
    """The smallest round step at least `value`: 1, 1.5, 2, 2.5, 3, 4, 5, 6
    or 8 times a power of ten, so that four steps read easily and the chart
    still fills most of its height."""
    if value <= 0:
        return 1
    power = 10 ** math.floor(math.log10(value))
    return next(m * power for m in NICE_STEPS if m * power >= value)


def axis_label(value: float) -> str:
    """A scale's value, short: 750, 2.5k, 1.2M."""
    if value >= 1_000_000:
        return f"{value / 1_000_000:g}M"
    if value >= 1000:
        return f"{value / 1000:g}k"
    return f"{value:g}"


def chart(
    current: list[float],
    previous: list[float],
    ticks: list[str],
    *,
    unit: str = "day",
    what: str = "visits",
    partial_last: bool = False,
    marks: Sequence[tuple[float, str]] = (),
    buckets: Sequence[str] = (),
    compared: str = "",
    usual: Sequence[tuple[float, float]] = (),
) -> Markup:
    """The main chart, drawn on the server: no chart library, no third-party
    request.

    Area and line for this period, the previous one as a dashed ghost line.
    When the period runs to now, its last bucket is still filling up: that
    segment is dashed, so a half day doesn't read as a drop. Colours come
    from `currentColor` inside ADS tone classes, so dark mode follows.
    `marks` are notes: where each falls, from 0 to 1, and its text, shown on
    a marker above the chart and as a line across it.

    `buckets` are the points' ISO dates (or hours): with them, `app.js`
    names the point under the pointer, and a drag across the chart opens
    the days it spans (`bucket_span`). `compared` names the ghost line.
    `usual` is a range per point, the fewest and the most expected: a band
    behind the lines.
    """
    width, height = 1000, 240
    # A scale of four steps, each a round number, the highest value under the top.
    # Counts are whole: a step under 1 would label fractions of a visit.
    highest = max([*current, *previous, *(high for _, high in usual)], default=0)
    scale = max(1, nice_step(highest / 4))
    top = scale * 4
    step = width / max(len(current) - 1, 1)

    def xy(series: list[float]) -> list[tuple[float, float]]:
        return [(i * step, height - v / top * height) for i, v in enumerate(series)]

    def path(pts: list[tuple[float, float]]) -> str:
        return " ".join(
            f"{'M' if i == 0 else 'L'}{x:.1f},{y:.1f}" for i, (x, y) in enumerate(pts)
        )

    now, ghost = xy(current), xy(previous)
    lows, highs = xy([low for low, _ in usual]), xy([high for _, high in usual])
    band = (
        Markup('<path d="{d} Z" fill="currentColor" fill-opacity=".12"/>').format(
            d=path(highs + lows[::-1])
        )
        if len(usual) > 1
        else ""
    )
    solid, tail = (now[:-1], now[-2:]) if partial_last and len(now) > 2 else (now, [])
    area = path(solid) + f" L{solid[-1][0]:.1f},{height} L0,{height} Z" if solid else ""
    grid = Markup("").join(
        Markup(
            '<line x1="0" x2="{w}" y1="{y:.0f}" y2="{y:.0f}" stroke="currentColor" '
            'stroke-opacity=".15" vector-effect="non-scaling-stroke"/>'
        ).format(w=width, y=height * f)
        for f in (0, 0.25, 0.5, 0.75)
    )
    # Outside the SVG, which stretches to the card's width: text in it would too.
    axis = Markup("").join(
        Markup('<span style="--at: {:.0f}%">{}</span>').format(
            100 - k * 25, axis_label(k * scale)
        )
        for k in range(5)
    )
    line = Markup(
        '<path d="{d}" fill="none" stroke="currentColor" stroke-width="{w}" '
        'stroke-dasharray="{dash}" vector-effect="non-scaling-stroke"/>'
    )
    ghost_path = line.format(d=path(ghost), w=1.5, dash="4 4") if len(ghost) > 1 else ""
    tail_path = line.format(d=path(tail), w=2, dash="3 4") if tail else ""
    # What app.js reads: each point's name, values and days, and the scale.
    spans = [bucket_span(iso, unit) for iso in buckets]
    if spans and partial_last:
        name, first, last = spans[-1]
        spans[-1] = (f"{name} (so far)", first, last)
    points = [
        [
            *span,
            value,
            previous[i] if i < len(previous) else None,
            list(usual[i]) if i < len(usual) else None,
        ]
        for i, (span, value) in enumerate(zip(spans, current, strict=False))
    ]
    data = {
        "unit": unit,
        "what": what,
        "compared": compared,
        "top": top,
        "points": points,
    }
    svg = Markup(
        '<svg class="abl-full" viewBox="0 0 {w} {h}" height="{h}" width="100%" '
        'preserveAspectRatio="none" role="img" '
        'aria-label="{what} per {unit}, this period and the previous one">'
        '<g class="abl-muted">{grid}{band}{ghost}</g>'
        '<g class="abl-toned abl-tone-info">'
        '<path d="{area}" fill="currentColor" fill-opacity=".12"/>'
        "{solid}{tail}</g>"
        '<g class="abl-toned abl-tone-warning">{lines}</g></svg>'
    ).format(
        w=width,
        h=height,
        unit=unit,
        what=what.capitalize(),
        grid=grid,
        band=band,
        ghost=ghost_path,
        area=area,
        solid=line.format(d=path(solid), w=2, dash="none"),
        tail=tail_path,
        lines=Markup("").join(
            Markup(
                '<line x1="{x:.1f}" x2="{x:.1f}" y1="0" y2="{h}" stroke="currentColor" '
                'stroke-dasharray="3 3" vector-effect="non-scaling-stroke"/>'
            ).format(x=x * width, h=height)
            for x, _ in marks
        ),
    )
    labels = Markup("").join(Markup("<span>{}</span>").format(t) for t in ticks)
    article = "an" if unit == "hour" else "a"
    # Outside the SVG, as the axis is: the markers keep their shape.
    markers = (
        Markup(
            '<div class="aa-chart__marks abl-tone-warning" aria-hidden="true">{}</div>'
        ).format(
            Markup("").join(
                Markup(
                    '<span class="abl-tip" style="--x: {:.2f}%" data-tip="{}">▼</span>'
                ).format(x * 100, text)
                for x, text in marks
            )
        )
        if marks
        else ""
    )
    return Markup(
        '<div class="aa-chart">{markers}<div class="aa-chart__axis" aria-hidden="true">'
        '{axis}</div><div class="aa-chart__plot"{data}>{svg}</div>'
        '<div class="abl-spread abl-muted aa-chart__ticks">{labels}</div></div>'
        '<div class="abl-muted">Peak {peak} {what} {article} {unit}</div>'
    ).format(
        markers=markers,
        axis=axis,
        data=Markup(' data-aa-chart="{}"').format(json.dumps(data)) if points else "",
        svg=svg,
        labels=labels,
        peak=num(max(current, default=0)),
        article=article,
        unit=unit,
        what=what,
    )


def bucket_span(iso: str, unit: str) -> tuple[str, str, str]:
    """A chart point's name, and the first and last local days it covers:
    "Tue 3 Mar, 14:00" for an hour, "Tue 3 Mar 2026" for a day, "March 2026"
    for a month."""
    if unit == "hour":
        moment = datetime.fromisoformat(iso)
        day = moment.date().isoformat()
        return f"{moment:%a} {moment.day} {moment:%b, %H:%M}", day, day
    first = date.fromisoformat(iso[:10])
    if unit == "month":
        last = first.replace(day=calendar.monthrange(first.year, first.month)[1])
        return f"{first:%B %Y}", first.isoformat(), last.isoformat()
    return f"{first:%a} {first.day} {first:%b %Y}", first.isoformat(), first.isoformat()


# The chart's last tick when the period runs to now, by unit.
LIVE_TICKS = {"hour": "Now", "day": "Today (so far)", "month": "This month (so far)"}


def chart_ticks(buckets: list[str], unit: str, *, live: bool) -> list[str]:
    """Four dates (or hours) under the chart, evenly spaced, from the chart's
    ISO bucket labels; the last says it's still going when the period runs
    to now."""
    if not buckets:
        return []
    picks = sorted({round(i * (len(buckets) - 1) / 3) for i in range(4)})

    def label(iso: str) -> str:
        moment = datetime.fromisoformat(iso)
        if unit == "hour":
            return f"{moment:%H:%M}"
        return f"{moment:%b %Y}" if unit == "month" else f"{moment.day} {moment:%b}"

    ticks = [label(buckets[i]) for i in picks]
    if live:
        ticks[-1] = LIVE_TICKS[unit]
    return ticks


# The exclusion rules in plain words: what a reader of the filtering page sees,
# next to the rule's name (`Visit.excluded_reason`).
REASONS = {
    ExcludedReason.DATACENTER: (
        "Hosting networks",
        "Visits from cloud and hosting providers",
    ),
    ExcludedReason.BOT_UA: ("Declared bots", "Crawlers, AI bots, HTTP libraries"),
    ExcludedReason.HEADLESS: (
        "Automated browsers",
        "Headless Chrome, webdriver, no language",
    ),
    ExcludedReason.REFERRER_SPAM: ("Referrer spam", "Referrers on Matomo's spam list"),
    ExcludedReason.COUNTRY: ("Blocked countries", "Countries this project leaves out"),
}


@cache
def _icons() -> dict[str, str]:
    return json.loads((STATIC_DIR / "icons.json").read_text())


def icon(name: str, classes: str = "abl-icon") -> Markup:
    """Tabler's icons (MIT), the subset in `static/icons.json`."""
    attributes = Markup('class="{}" aria-hidden="true" focusable="false"').format(
        classes
    )
    svg = _icons()[name].replace("CLASS_SLOT", attributes)
    return Markup(svg)  # noqa: S704 - our own icon file, not input


@cache
def mark() -> Markup:
    """Passerby's mark, `static/passerby.svg`: rising bars, and a passer-by.
    Inline, so that theme.css can turn its navy white on a dark ground.
    `static/favicon.png` is the same at 64 px:
    `rsvg-convert -w 64 static/passerby.svg -o static/favicon.png`."""
    svg = (STATIC_DIR / "passerby.svg").read_text()
    attributes = 'class="aa-mark" aria-hidden="true" focusable="false" '
    return Markup(svg.replace("<svg ", "<svg " + attributes, 1))  # noqa: S704 - our own file, not input


def flag(code: str | None) -> str:
    """The flag emoji of an ISO 3166 alpha-2 code; empty if it isn't one."""
    if not code or len(code) != 2 or not code.isascii() or not code.isalpha():
        return ""
    return "".join(chr(0x1F1E6 + ord(c) - ord("A")) for c in code.upper())


def country_name(code: str) -> str:
    """A country's everyday name ("South Korea", not "Korea, Republic of"), or
    the code itself if it isn't one."""
    country = pycountry.countries.get(alpha_2=code.upper()) if code else None
    if country is None:
        return code
    return getattr(country, "common_name", None) or country.name


def language_name(code: str) -> str:
    """A language's name from its ISO 639 code ("French" for fr), or the
    code itself if it isn't one."""
    found = None
    if code:
        found = pycountry.languages.get(
            **{"alpha_2" if len(code) == 2 else "alpha_3": code.lower()}
        )
    return found.name if found else code


# What a filter is called, by its query parameter (reporting.filters).
FILTER_LABELS = {
    "site": "Site",
    "page": "Page",
    "referrer": "Referrer",
    "country": "Country",
    "device": "Device",
    "browser": "Browser",
    "browser_version": "Browser version",
    "os": "Operating system",
    "os_version": "System version",
    "screen": "Screen size",
    "language": "Language",
    "event": "Event",
}


def value_label(key: str, value: str) -> str:
    """A filter's value as the pages show it: a country's flag and name, a
    language's name, a screen size capitalised; others as they are."""
    if key == "country":
        return f"{flag(value)} {country_name(value)}".strip()
    if key == "language":
        return language_name(value)
    if key == "screen":
        return value.capitalize()
    return value


def asset(path: str) -> str:
    """A static file's URL with a fingerprint of its content: when the file
    changes, so does its URL, and browsers fetch it at once rather than
    keep a cached copy for the day static files are cached."""
    file = STATIC_DIR / path
    return f"{STATIC_URL}/{path}?v={_fingerprint(file, file.stat().st_mtime_ns)}"


@cache
def _fingerprint(file: Path, mtime_ns: int) -> str:
    """Read again only when the file is modified (while developing)."""
    return sha256(file.read_bytes()).hexdigest()[:12]


@dataclass(frozen=True)
class Asset:
    """An `asset()` URL computed when a template prints it, for the design
    system's shell, which takes its stylesheet and script URLs as values."""

    path: str

    def __str__(self) -> str:
        return asset(self.path)


def _viewbox(svg: Path) -> str:
    """An SVG's viewBox, as written in it."""
    found = re.search(r'viewBox="([^"]+)"', svg.read_text())
    assert found, svg
    return found.group(1)


GLOBALS = {
    "static": STATIC_URL,
    "asset": asset,
    # The world map's, as scripts/build_world_map.py drew it.
    "world_viewbox": _viewbox(STATIC_DIR / "world.svg"),
    "min_visits": MIN_VISITS,
    "max_note": MAX_NOTE,
    "stylesheet": Asset("ads/ads.css"),
    "shell_script": Asset("ads/shell.js"),
    "restore_script": Asset("ads/restore.js"),
    "num": num,
    "duration": duration,
    "change": change,
    "points_change": points_change,
    "spark": spark,
    "chart": chart,
    "icon": icon,
    "mark": mark,
    "flag": flag,
    "tones": TONES,
    "country_name": country_name,
    "filter_labels": FILTER_LABELS,
    "value_label": value_label,
    "when": when,
    "lasted": lasted,
    "chart_ticks": chart_ticks,
    "reasons": REASONS,
    "ai_assistants": AI_ASSISTANTS,
}
