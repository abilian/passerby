"""A project's public pages, under its public key: a status page of its
watched sites, and images for any page to show, such as a README or a
site's footer: an uptime badge, a visit counter, a card of the month's
visits. They give aggregate figures alone, as a consent-exempt project
shows them, and nothing of the incidents but when they were."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from html import escape
from typing import TYPE_CHECKING

from dishka.integrations.litestar import FromDishka, inject
from litestar import Controller, Response, get
from litestar.exceptions import NotFoundException
from litestar.params import FromPath  # noqa: TC002 - Litestar reads it at runtime
from litestar.response import Template
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: TC002 - Dishka

from passerby.liveness.models import Incident
from passerby.liveness.status import uptime_pct, uptimes
from passerby.organizations.access import editors, first_timezone
from passerby.projects.models import Project, Site
from passerby.reporting.periods import EARLIEST_DAY, Period
from passerby.reporting.stats import AsyncStatsService  # noqa: TC001 - Dishka
from passerby.text import DASH, num

if TYPE_CHECKING:
    from passerby.liveness.status import Uptime

# The spans of the status page; the badge gives the uptime over BADGE_SPAN.
SPANS = {
    "24 hours": timedelta(days=1),
    "7 days": timedelta(days=7),
    "30 days": timedelta(days=30),
    "90 days": timedelta(days=90),
}
BADGE_SPAN = "30 days"
CARD_SPAN = timedelta(days=30)
ALL_TIME = datetime.combine(EARLIEST_DAY, time(), UTC)
# Pages that embed them ask again within minutes; the figures can wait.
CACHED = {"Cache-Control": "public, max-age=300"}
SVG = "image/svg+xml"
GREEN, RED, GREY = "#2f9e44", "#e03131", "#868e96"


async def public_project(db: AsyncSession, key: str) -> Project:
    project = await db.scalar(
        select(Project).where(Project.public_key == key, Project.public_key != "")
    )
    if project is None:
        raise NotFoundException(detail="No such page")
    return project


def badge(label: str, value: str, color: str) -> str:
    """A badge in the usual shape: a grey label, a colored value."""
    # ponytail: widths from a mean character width; measure text if it shows.
    left, right = 6 * len(label) + 12, 6 * len(value) + 12
    width = left + right
    label, value = escape(label), escape(value)
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="20" role="img" aria-label="{label}: {value}">
<title>{label}: {value}</title>
<rect width="{left}" height="20" rx="3" fill="#555"/>
<rect x="{left}" width="{right}" height="20" rx="3" fill="{color}"/>
<rect x="{left}" width="4" height="20" fill="{color}"/>
<g fill="#fff" font-family="Verdana,DejaVu Sans,sans-serif" font-size="11" text-anchor="middle">
<text x="{left / 2}" y="14">{label}</text>
<text x="{left + right / 2}" y="14">{value}</text>
</g></svg>"""


def card(name: str, visits: str, change: str) -> str:
    """The month's visits, against the month before."""
    name, visits, change = escape(name), escape(visits), escape(change)
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="240" height="96" role="img" aria-label="{name}: {visits} visits in 30 days, {change}">
<title>{name}: {visits} visits in 30 days, {change}</title>
<rect x=".5" y=".5" width="239" height="95" rx="8" fill="#fff" stroke="#dee2e6"/>
<g font-family="system-ui,-apple-system,Segoe UI,Roboto,sans-serif" fill="#212529">
<text x="16" y="26" font-size="13" font-weight="600">{name}</text>
<text x="16" y="62" font-size="28" font-weight="700">{visits}</text>
<text x="16" y="82" font-size="12" fill="#495057">visits in 30 days · {change}</text>
</g></svg>"""


def change_text(now: int | None, before: int | None) -> str:
    """The change from `before` to `now`; a dash when one is held back."""
    if now is None or before is None:
        return DASH
    if before == 0:
        return "new" if now else DASH
    return f"{(now - before) * 100 / before:+.0f}%"


@dataclass(frozen=True)
class SiteStatus:
    """A watched site on the status page: up or down, and its uptime over
    each of SPANS."""

    hostname: str
    down: bool
    pending: bool  # not checked yet
    uptime: dict[str, float]


async def statuses(
    db: AsyncSession, project: Project, now: datetime
) -> tuple[list[SiteStatus], list[tuple[Site, Incident]]]:
    """The watched sites, and their incidents over the longest span."""
    watched: list[Uptime] = [
        up for up in await uptimes(db, [project.id], now) if not up.site.archived_at
    ]
    start = now - max(SPANS.values())
    rows = (
        await db.execute(
            select(Site, Incident)
            .join(Incident, Incident.site_id == Site.id)
            .where(
                Site.id.in_([up.site.id for up in watched]),
                (Incident.ended_at.is_(None)) | (Incident.ended_at >= start),
            )
            .order_by(Incident.started_at.desc())
        )
    ).tuples()
    incidents = list(rows)
    found = [
        SiteStatus(
            hostname=up.site.hostname,
            down=up.down_since is not None,
            pending=up.last is None,
            uptime={
                name: uptime_pct(
                    [i for s, i in incidents if s.id == up.site.id],
                    max(now - span, up.site.created_at),
                    now,
                )
                for name, span in SPANS.items()
            },
        )
        for up in watched
    ]
    return found, incidents


class PublicController(Controller):
    path = "/p"
    include_in_schema = False

    @get("/{key:str}/")
    @inject
    async def status(
        self,
        key: FromPath[str],
        db: FromDishka[AsyncSession],
        stats: FromDishka[AsyncStatsService],
    ) -> Template:
        """Whether the project's watched sites are up, how often they were,
        and when they weren't."""
        project = await public_project(db, key)
        sites, incidents = await statuses(db, project, stats.now)
        people = await editors(db, [project.organization_id])
        return Template(
            "public_status.html",
            context={
                "project": project,
                "sites": sites,
                "spans": list(SPANS),
                "incidents": incidents,
                "tz": str(first_timezone(people[project.organization_id])),
                "now": stats.now,
            },
            headers={"Cache-Control": "public, max-age=60"},
        )

    @get("/{key:str}/uptime.svg")
    @inject
    async def uptime_badge(
        self,
        key: FromPath[str],
        db: FromDishka[AsyncSession],
        stats: FromDishka[AsyncStatsService],
    ) -> Response[str]:
        """ "uptime | 99.95%" over BADGE_SPAN, for all the watched sites;
        red while one is down."""
        project = await public_project(db, key)
        sites, _ = await statuses(db, project, stats.now)
        if not sites:
            svg = badge("uptime", "not monitored", GREY)
        else:
            worst = min(site.uptime[BADGE_SPAN] for site in sites)
            down = any(site.down for site in sites)
            svg = badge(
                "uptime", "down" if down else f"{worst:.2f}%", RED if down else GREEN
            )
        return Response(svg, media_type=SVG, headers=CACHED)

    @get("/{key:str}/visits.svg")
    @inject
    async def counter(
        self,
        key: FromPath[str],
        db: FromDishka[AsyncSession],
        stats: FromDishka[AsyncStatsService],
    ) -> Response[str]:
        """ "visits | 12,345": every visit counted."""
        project = await public_project(db, key)
        summary = (await stats.get_summaries([project], Period(ALL_TIME, stats.now)))[
            project.id
        ]
        shown = stats.shown(project, summary.visits)
        svg = badge("visits", DASH if shown is None else num(shown), "#1c7ed6")
        return Response(svg, media_type=SVG, headers=CACHED)

    @get("/{key:str}/card.svg")
    @inject
    async def stat_card(
        self,
        key: FromPath[str],
        db: FromDishka[AsyncSession],
        stats: FromDishka[AsyncStatsService],
    ) -> Response[str]:
        """The last CARD_SPAN's visits, against the span before."""
        project = await public_project(db, key)
        period = Period.last(CARD_SPAN, stats.now)
        summaries = await stats.get_summaries([project], period)
        before = await stats.get_summaries([project], period.previous)
        visits = stats.shown(project, summaries[project.id].visits)
        previous = stats.shown(project, before[project.id].visits)
        svg = card(
            project.name,
            DASH if visits is None else num(visits),
            change_text(visits, previous),
        )
        return Response(svg, media_type=SVG, headers=CACHED)
