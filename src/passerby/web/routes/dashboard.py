"""Dashboard: all of the user's projects at a glance."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal
from zoneinfo import ZoneInfo

from dishka.integrations.litestar import FromDishka, inject
from litestar import Controller, Request, get
from litestar.params import FromQuery  # noqa: TC002 - Litestar reads it at runtime
from litestar.response import Stream, Template
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: TC002 - Dishka

from passerby.accounts.models import User  # noqa: TC001 - Dishka
from passerby.liveness.status import Uptime, uptimes
from passerby.projects.models import ProjectStar
from passerby.reporting.attention import WATCHED, Problem, find_attention, worst
from passerby.reporting.periods import Period, bucket_labels, choose_range
from passerby.reporting.stats import AsyncStatsService, Overview, Summary
from passerby.text import when
from passerby.web.auth.guards import auth_guard
from passerby.web.exports import csv_download, csv_line, csv_number, slugify
from passerby.web.forms import (
    RangeKey,
    RememberedCompare,
    RememberedRange,
    chosen_compare,
    range_context,
)
from passerby.web.pages import compare_context
from passerby.web.ui import Sidebar  # noqa: TC001 - Dishka

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from uuid import UUID


def change_ratio(figures: Overview) -> float:
    """How much a project moved: 1.3 for +30%. A project new in this period
    counts as moving a lot; one with nothing in either period, not at all."""
    before = figures.previous.visits
    if not before:
        return 2.0 if figures.visits else 1.0
    return figures.visits / before


def _descending(name: str) -> Callable[[dict[str, Any]], float | None]:
    """A figure, the largest first; None for a project without it (no
    visits), which sort_rows puts last."""

    def value(row: dict[str, Any]) -> float | None:
        figure = getattr(row["stats"], name)
        return -figure if figure is not None else None

    return value


# Each column the overview sorts by, in its natural order: names A to Z,
# figures the largest first, the biggest change either way first, alerts the
# worst first. The table's headers link to these; "-" reverses one.
SORTS: dict[str, Callable[[dict[str, Any]], Any]] = {
    "name": lambda row: row["project"].name.casefold(),
    "visits": _descending("visits"),
    "change": lambda row: -abs(change_ratio(row["stats"]) - 1),
    "pageviews": _descending("pageviews"),
    "pages": _descending("pageviews_per_visit"),
    "bounce": _descending("bounce_rate_pct"),
    "duration": _descending("avg_visit_duration"),
    "conversions": _descending("conversions"),
    "alerts": lambda row: (worst(row["problems"]), -row["stats"].visits),
}
DEFAULT_SORT = "visits"
# The overview's range until one is chosen: a week, shorter than a report's.
DASHBOARD_RANGE = "7d"


def sort_rows(rows: list[dict[str, Any]], sort: str) -> list[dict[str, Any]]:
    """The rows in the order a sort parameter names ("bounce", or "-bounce"
    for the other way round), starred projects first whatever the order."""
    key = SORTS.get(sort.removeprefix("-"), SORTS[DEFAULT_SORT])
    with_value = [row for row in rows if key(row) is not None]
    without = [row for row in rows if key(row) is None]  # last, either way
    ordered = sorted(with_value, key=key, reverse=sort.startswith("-")) + without
    return sorted(ordered, key=lambda row: not row.get("starred"))  # stable


def grouped(
    rows: list[dict[str, Any]], sidebar: Sidebar
) -> list[tuple[str, list[dict[str, Any]]]]:
    """The rows under their organization's name, then those of the projects
    shared with the user; all together, without a name, for someone who
    belongs to one organization at most."""
    if not sidebar.by_organization:
        return [("", rows)] if rows else []
    names = [(o.id, o.name) for o in sidebar.organizations]
    theirs = {organization_id for organization_id, _ in names}
    groups = [
        (name, [row for row in rows if row["project"].organization_id == one])
        for one, name in names
    ]
    groups.append((
        "Shared with you",
        [row for row in rows if row["project"].organization_id not in theirs],
    ))  # fmt: skip
    return [group for group in groups if group[1]]


def weighted(name: str, figures: Sequence[Summary]) -> float | None:
    """A figure's average over projects, weighted by their visits."""
    visits = sum(f.visits for f in figures)
    if not visits:
        return None
    return sum((getattr(f, name) or 0) * f.visits for f in figures) / visits


def totals(overview: Sequence[Overview]) -> Overview:
    """The figures of all the projects together."""
    visits = sum(f.visits for f in overview)
    pageviews = sum(f.pageviews for f in overview)
    previous = [f.previous for f in overview]
    converted = [f.conversions for f in overview if f.conversions is not None]
    return Overview(
        visits=visits,
        pageviews=pageviews,
        pageviews_per_visit=pageviews / visits if visits else None,
        bounce_rate_pct=weighted("bounce_rate_pct", overview),
        avg_visit_duration=weighted("avg_visit_duration", overview),
        previous=Summary(
            visits=sum(f.visits for f in previous),
            pageviews=sum(f.pageviews for f in previous),
            bounce_rate_pct=weighted("bounce_rate_pct", previous),
        ),
        excluded=sum(f.excluded for f in overview),
        prev_excluded=sum(f.prev_excluded for f in overview),
        online=sum(f.online or 0 for f in overview),  # those held back left out
        spark=tuple(sum(day) for day in zip(*(f.spark for f in overview), strict=True)),
        spark_previous=tuple(
            sum(day) for day in zip(*(f.spark_previous for f in overview), strict=True)
        ),
        conversions=sum(converted) if converted else None,
    )


# The tones of a watched site's states, the worst first.
WatchTone = Literal["danger", "warning", "success", "neutral"]
WORST_FIRST: list[WatchTone] = ["danger", "warning", "success", "neutral"]


@dataclass(frozen=True)
class Watch:
    """Watched sites on the overview, a project's or one: the tone of the
    worst, the lowest share of checks answered over 30 days, in %, and a
    sentence per site."""

    tone: WatchTone
    availability: float | None
    said: str


def watch(ups: Sequence[Uptime], tz: str) -> Watch:
    """How the sites `ups` are doing, the worst first: one down, one that
    failed its last check, then those up; grey until a first check."""

    def state(up: Uptime) -> tuple[WatchTone, str]:
        if up.down_since:
            return "danger", f"down since {when(up.down_since, tz)}"
        if up.last and not up.last.ok:
            return "warning", up.last.reason
        return ("success", "up") if up.last else ("neutral", "not checked yet")

    states = [state(up) for up in ups]
    said = [
        f"{up.site.hostname}: {text}"
        + (
            f", {up.availability:.2f}% over 30 days"
            if up.availability is not None
            else ""
        )
        for up, (_, text) in zip(ups, states, strict=True)
    ]
    rates = [up.availability for up in ups if up.availability is not None]
    return Watch(
        tone=min((tone for tone, _ in states), key=WORST_FIRST.index),
        availability=min(rates, default=None),
        said=". ".join(said),
    )


def overview_csv(context: dict[str, Any]) -> Stream:
    """The overview's table as CSV, from its page's context: a line per
    project, then one per site of those with several, in the page's order;
    rates in %, durations in seconds, figures held back left empty."""
    comparing = context["compare"] != "none"
    converting = context["totals"].conversions is not None
    named = any(title for title, _ in context["groups"])
    header = [*(["Organization"] if named else []), "Project", "Site", "Visits"]
    if comparing:
        header.append(f"Visits, {context['compared_with']}")
    header += [
        "Page views",
        "Pages per visit",
        "Bounce rate (%)",
        "Average duration (s)",
        *(["Conversions"] if converting else []),
        *(["Uptime over 30 days (%)"] if context["watching"] else []),
        "Alerts",
    ]

    def line(
        title: str,
        project: str,
        site: str,
        figures: Summary,
        before: int | None,
        conversions: int | None,
        watched: Watch | None,
        alerts: str,
    ) -> str:
        values: list[Any] = [*([title] if named else []), project, site, figures.visits]
        if comparing:
            values.append("" if before is None else before)
        return csv_line(
            [
                *values,
                figures.pageviews,
                csv_number(figures.pageviews_per_visit),
                csv_number(figures.bounce_rate_pct),
                csv_number(figures.avg_visit_duration),
                *([csv_number(conversions)] if converting else []),
                *(
                    [csv_number(watched.availability if watched else None)]
                    if context["watching"]
                    else []
                ),
                alerts,
            ]
        )

    lines = [csv_line(header)]
    for title, rows in context["groups"]:
        for row in rows:
            name, figures = row["project"].name, row["stats"]
            alerts = ". ".join(problem.title for problem in row["problems"])
            lines.append(
                line(
                    title,
                    name,
                    "",
                    figures,
                    figures.previous.visits,
                    figures.conversions,
                    row["watch"],
                    alerts,
                )
            )
            if len(figures.sites) > 1:
                lines += [
                    line(
                        title,
                        name,
                        site.hostname,
                        site,
                        site.prev_visits,
                        None,
                        row["site_watch"].get(site.hostname),
                        "",
                    )
                    for site in figures.sites
                ]
    shown_as = context["shown_as"]
    return csv_download(
        lines, f"{slugify(shown_as)}-overview.csv" if shown_as else "overview.csv"
    )


class DashboardController(Controller):
    path = "/dashboard"
    guards = [auth_guard]  # noqa: RUF012
    include_in_schema = False  # pages, not the API: /docs is the API's

    @get(["/", "/csv"])
    @inject
    async def dashboard_view(
        self,
        request: Request,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        stats_service: FromDishka[AsyncStatsService],
        db: FromDishka[AsyncSession],
        range_key: RangeKey = "",
        remembered: RememberedRange = "",
        start: FromQuery[str] = "",
        end: FromQuery[str] = "",
        sort: FromQuery[str] = DEFAULT_SORT,
        starred: FromQuery[str] = "",
        archived: FromQuery[str] = "",
        label: FromQuery[str] = "",
        organization: FromQuery[str] = "",
        compare: FromQuery[str] = "",
        remembered_compare: RememberedCompare = "",
    ) -> Template | Stream:
        """The user's projects, and those shared with them, and their figures
        over a range, compared as chosen (`compare`, as on a report), with the
        alerts the bell counts. `sort` names a column
        ("-" reverses it); `starred` keeps the starred projects only;
        `archived` shows the archived ones instead, their figures alone;
        `label` keeps those of the user's that have it; `organization` (an
        id), those of one they belong to. The totals, the chart and the top
        pages, referrers and countries are those of the projects shown. Under /csv, the table as CSV (overview_csv)."""
        if sort.removeprefix("-") not in SORTS:
            sort = DEFAULT_SORT
        label = sidebar.label_named(label.strip())
        listed = sidebar.archived if archived else sidebar.projects + sidebar.shared
        stars = set(
            await db.scalars(
                select(ProjectStar.project_id).where(ProjectStar.user_id == user.id)
            )
        )
        projects = sidebar.labelled(listed, label) if label else listed
        org = next((o for o in sidebar.organizations if o.id == organization), None)
        if org:
            projects = [p for p in projects if p.organization_id == org.id]
        shown = [p for p in projects if p.id in stars or not starred]
        tz = ZoneInfo(user.timezone)
        now = stats_service.now  # one clock for the period, the alerts, "live"
        key = range_key or remembered or DASHBOARD_RANGE
        choice = await choose_range(db, shown, key, tz, now, start, end)
        compare = chosen_compare(compare, remembered_compare)
        overview = await stats_service.get_overview(shown, choice.period, tz, compare)
        # The bell's, whatever the period: for those who set a project up to
        # fix; who only reads it sees the figures only, and an archived one
        # records nothing to fix. Its figures are the page's on the default
        # range, the last WATCHED compared with the one before.
        mine = [] if archived else [p for p in shown if p in sidebar.projects]
        same = choice.period == Period.last(WATCHED, now) and compare == "previous"
        problems: dict[UUID, list[Problem]] = defaultdict(list)
        for project, problem in (
            await find_attention(
                stats_service,
                user,
                mine,
                is_staff=False,
                overview=overview if same else None,
            )
        ).problems:
            problems[project.id].append(problem)
        # The watched sites, as on the report; not those archived, nor
        # those of archived projects, checked no more.
        watched: dict[UUID, list[Uptime]] = {}
        for up in [] if archived else await uptimes(db, [p.id for p in shown], now):
            if not up.site.archived_at:
                watched.setdefault(up.site.project_id, []).append(up)
        rows = [
            {
                "project": p,
                "stats": overview[p.id],
                "starred": p.id in stars,
                "problems": problems.get(p.id, []),
                "watch": watch(watched[p.id], tz.key) if p.id in watched else None,
                "site_watch": {
                    up.site.hostname: watch([up], tz.key)
                    for up in watched.get(p.id, [])
                },
            }
            for p in shown
        ]
        context = {
            "user": user,
            "sidebar": sidebar,
            "groups": grouped(sort_rows(rows, sort), sidebar),
            "sort": sort,
            "starred": bool(starred),
            "archived": bool(archived),
            "label": label,
            "organization": org,
            # What the page shows, when not all: a label's, an organization's.
            "shown_as": label or (org.name if org else ""),
            # The chart's points: the period's hours, days or months.
            "buckets": bucket_labels(choice.period, tz),
            # Its band: what the weeks before make usual (get_usual).
            "usual": await stats_service.get_usual(shown, choice.period, tz),
            **compare_context(compare),
            "watching": bool(watched),
            "labels": sidebar.label_names(listed),
            "any_archived": bool(sidebar.archived),
            "any_star": bool(stars),
            "totals": totals([overview[p.id] for p in shown]) if shown else None,
            # Their top pages, referrers and countries, together.
            "combined": await stats_service.get_combined(shown, choice.period)
            if shown
            else {},
            **range_context(
                choice,
                now,
                start,
                end,
                sort=sort,
                starred=starred,
                archived=archived,
                label=label,
                organization=org.id if org else "",
            ),
        }
        if request.url.path.endswith("/csv"):
            return overview_csv(context)
        return Template("dashboard/index.html", context=context)
