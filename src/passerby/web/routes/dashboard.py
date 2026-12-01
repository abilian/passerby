"""Dashboard: all of the user's projects at a glance."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from dishka.integrations.litestar import FromDishka, inject
from litestar import Controller, get
from litestar.params import FromQuery  # noqa: TC002 - Litestar reads it at runtime
from litestar.response import Template
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: TC002 - Dishka

from passerby.accounts.models import User  # noqa: TC001 - Dishka
from passerby.projects.models import ProjectStar
from passerby.reporting.attention import (
    dismissed,
    project_problems,
    site_problems,
    worst,
)
from passerby.reporting.periods import choose_range
from passerby.reporting.stats import AsyncStatsService, Overview, Summary
from passerby.web.auth.guards import auth_guard
from passerby.web.forms import RangeKey, RememberedRange, range_context
from passerby.web.ui import Sidebar  # noqa: TC001 - Dishka

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence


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
    "pages": _descending("pageviews_per_visit"),
    "bounce": _descending("bounce_rate_pct"),
    "duration": _descending("avg_visit_duration"),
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
    )


class DashboardController(Controller):
    path = "/dashboard"
    guards = [auth_guard]  # noqa: RUF012
    include_in_schema = False  # pages, not the API: /docs is the API's

    @get("/")
    @inject
    async def dashboard_view(
        self,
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
    ) -> Template:
        """The user's projects, and those shared with them, and their figures
        over a range, compared with the period before. `sort` names a column
        ("-" reverses it); `starred` keeps the starred projects only;
        `archived` shows the archived ones instead, their figures alone;
        `label` keeps those of the user's that have it. The totals are those
        of the projects shown."""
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
        shown = [p for p in projects if p.id in stars or not starred]
        tz = ZoneInfo(user.timezone)
        now = stats_service.now  # one clock for the period, the alerts, "live"
        key = range_key or remembered or DASHBOARD_RANGE
        choice = await choose_range(db, shown, key, tz, now, start, end)
        overview = await stats_service.get_overview(shown, choice.period, tz)
        hidden = await dismissed(db, user, now)
        # For those who set a project up to fix: who only reads it sees the
        # figures only, and an archived one records nothing to fix.
        mine = [] if archived else [p for p in shown if p in sidebar.projects]
        problems = {
            p.id: project_problems(overview[p.id], now, user.timezone) for p in mine
        }
        for project, problem in await site_problems(db, mine, now, user.timezone):
            problems[project.id].append(problem)
        problems = {
            pid: sorted(
                (p for p in found if p.key(pid) not in hidden),
                key=lambda problem: worst([problem]),
            )
            for pid, found in problems.items()
        }
        rows = [
            {
                "project": p,
                "stats": overview[p.id],
                "starred": p.id in stars,
                "problems": problems.get(p.id, []),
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
            "labels": sidebar.label_names(listed),
            "any_archived": bool(sidebar.archived),
            "any_star": bool(stars),
            "totals": totals([overview[p.id] for p in shown]) if shown else None,
            **range_context(
                choice,
                now,
                start,
                end,
                sort=sort,
                starred=starred,
                archived=archived,
                label=label,
            ),
        }
        return Template("dashboard/index.html", context=context)
