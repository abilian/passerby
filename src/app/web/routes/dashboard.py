"""Dashboard: all of the user's projects at a glance."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any
from zoneinfo import ZoneInfo

from advanced_alchemy.filters import OrderBy
from dishka.integrations.litestar import FromDishka, inject
from litestar import Controller, get, post
from litestar.params import FromQuery  # noqa: TC002 - Litestar reads it at runtime
from litestar.response import Redirect, Template
from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: TC002 - Dishka

from app.accounts.models import User  # noqa: TC001 - Dishka
from app.db import utcnow
from app.projects.models import ProjectStar
from app.reporting.attention import (
    DISMISS_FOR,
    project_problems,
    unclaimed_key,
    worst,
)
from app.reporting.models import Dismissal
from app.reporting.periods import choose_range
from app.reporting.stats import AsyncStatsService, Overview, Summary
from app.web.auth.guards import auth_guard
from app.web.forms import FormBody, RangeKey, range_context
from app.web.repositories import (  # noqa: TC001 - Dishka
    AsyncUnclaimedHostRepository,
)
from app.web.ui import Sidebar  # noqa: TC001 - Dishka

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


def sort_rows(rows: list[dict[str, Any]], sort: str) -> list[dict[str, Any]]:
    """The rows in the order a sort parameter names ("bounce", or "-bounce"
    for the other way round), starred projects first whatever the order."""
    key = SORTS.get(sort.removeprefix("-"), SORTS[DEFAULT_SORT])
    with_value = [row for row in rows if key(row) is not None]
    without = [row for row in rows if key(row) is None]  # last, either way
    ordered = sorted(with_value, key=key, reverse=sort.startswith("-")) + without
    return sorted(ordered, key=lambda row: not row.get("starred"))  # stable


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
        online=sum(f.online for f in overview),
        spark=tuple(sum(day) for day in zip(*(f.spark for f in overview), strict=True)),
    )


# At most this many problems dismissed at once: one form's worth.
MAX_DISMISSED = 500


@dataclass
class DismissForm:
    keys: str  # the problems shown, space-separated (Problem.key, unclaimed_key)
    next: str = "/dashboard/"  # the overview, with its range and order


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
        host_repo: FromDishka[AsyncUnclaimedHostRepository],
        db: FromDishka[AsyncSession],
        range_key: RangeKey = "7d",
        start: FromQuery[str] = "",
        end: FromQuery[str] = "",
        sort: FromQuery[str] = DEFAULT_SORT,
        starred: FromQuery[str] = "",
    ) -> Template:
        """The user's projects, and those shared with them, and their figures
        over a range, compared with the period before. `sort` names a column
        ("-" reverses it); `starred` keeps the starred projects only."""
        if sort.removeprefix("-") not in SORTS:
            sort = DEFAULT_SORT
        projects = sidebar.projects + sidebar.shared
        stars = set(
            await db.scalars(
                select(ProjectStar.project_id).where(ProjectStar.user_id == user.id)
            )
        )
        tz = ZoneInfo(user.timezone)
        now = stats_service.now  # one clock for the period, the alerts, "live"
        choice = await choose_range(db, projects, range_key, tz, now, start, end)
        overview = await stats_service.get_overview(projects, choice.period, tz)
        dismissed = set(
            await db.scalars(
                select(Dismissal.key).where(
                    Dismissal.user_id == user.id,
                    Dismissal.created_at > now - DISMISS_FOR,
                )
            )
        )
        shown = [p for p in projects if p.id in stars or not starred]
        # The owner's to fix: a viewer sees the figures only.
        problems = {
            p.id: [
                problem
                for problem in project_problems(overview[p.id], now, user.timezone)
                if problem.key(p.id) not in dismissed
            ]
            for p in shown
            if p.owner_id == user.id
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
        # Hits nobody claims: an administrator's problem, not a project's.
        unclaimed = [
            host
            for host in (
                await host_repo.get_many(OrderBy(field_name="hits", sort_order="desc"))
                if sidebar.is_staff
                else []
            )
            if unclaimed_key(host.hostname) not in dismissed
        ]
        unclaimed_keys = [unclaimed_key(host.hostname) for host in unclaimed]
        dismiss_keys = [
            problem.key(project_id)
            for project_id, found in problems.items()
            for problem in found
        ] + unclaimed_keys
        context = {
            "user": user,
            "sidebar": sidebar,
            "rows": sort_rows(rows, sort),
            "sort": sort,
            "starred": bool(starred),
            "any_star": bool(stars),
            "totals": totals([overview[p.id] for p in shown]) if shown else None,
            # The worst first, starred or not.
            "attention": sorted(
                (row for row in rows if row["problems"]), key=SORTS["alerts"]
            ),
            "unclaimed": unclaimed,
            "dismiss_keys": " ".join(dismiss_keys),
            "unclaimed_keys": " ".join(unclaimed_keys),
            **range_context(choice, now, start, end, sort=sort, starred=starred),
        }
        return Template("dashboard/index.html", context=context)

    @post("/dismiss")
    @inject
    async def dismiss(
        self,
        user: FromDishka[User],
        db: FromDishka[AsyncSession],
        data: Annotated[DismissForm, FormBody],
    ) -> Redirect:
        """Hide the problems listed for a while (DISMISS_FOR); then back to
        the overview, as it was."""
        keys = {key[:300] for key in data.keys.split()[:MAX_DISMISSED]}
        await db.execute(
            delete(Dismissal).where(
                Dismissal.user_id == user.id,
                or_(
                    Dismissal.key.in_(keys),
                    Dismissal.created_at <= utcnow() - DISMISS_FOR,
                ),
            )
        )
        db.add_all(Dismissal(user_id=user.id, key=key) for key in keys)
        # Only back to the overview: a form's target is no open redirect.
        page = "/dashboard/"
        return Redirect(path=data.next if data.next.startswith(page) else page)
