"""What a project's reports leave out, and why: the filtering page, and
the rules re-applied, extended from it."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Annotated
from zoneinfo import ZoneInfo

from dishka.integrations.litestar import FromDishka, inject
from litestar import Controller, get, post
from litestar.exceptions import (
    ClientException,
    PermissionDeniedException,
)
from litestar.params import FromQuery  # noqa: TC002 - Litestar reads it at runtime
from litestar.response import Redirect, Template
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: TC002 - Dishka

from passerby.accounts.models import User  # noqa: TC001 - Dishka
from passerby.db import utcnow
from passerby.filtering.rules import (
    add_hosting_network,
    add_spam_referrer,
    looks_like_hosting,
)
from passerby.housekeeping.reapply import reapply_rules
from passerby.projects.models import (
    Project,  # noqa: TC001 - Dishka
)
from passerby.reporting.periods import choose_range
from passerby.reporting.stats import AsyncStatsService  # noqa: TC001 - Dishka
from passerby.web.auth.guards import (
    auth_guard,
    superuser_guard,
)
from passerby.web.forms import (
    FormBody,
    FormError,
    RangeKey,
    RememberedRange,
    parse_asn,
    parse_asns,
    parse_domain,
    range_context,
)
from passerby.web.ui import Sidebar  # noqa: TC001 - Dishka


@dataclass
class RangeForm:
    """The displayed period, carried by a form."""

    range: str = ""
    start: str = ""
    end: str = ""


@dataclass
class LeaveOutForm(RangeForm):
    """A counted network to leave out, from the filtering page."""

    asn: str = ""
    org: str = ""
    everywhere: str = ""  # an administrator's choice: every project


@dataclass
class SpamForm(RangeForm):
    """A counted referrer to add to the spam list, from the filtering page."""

    domain: str = ""


async def back_after_reapplying(
    db: AsyncSession, user: User, project: Project, data: RangeForm, **params: str
) -> Redirect:
    """Re-apply the rules to the visits since the period's start, and go back
    to the filtering page, which says how many changed."""
    tz = ZoneInfo(user.timezone)
    choice = await choose_range(
        db, [project], data.range, tz, utcnow(), data.start, data.end
    )
    changes = await reapply_rules(db, [project], since=choice.period.start)
    params |= {"range": choice.key, "reapplied": str(sum(changes.values()))}
    if choice.key == "custom":
        params |= {"start": data.start, "end": data.end}
    return Redirect(path=f"/projects/{project.id}/filtering/", query_params=params)


class FilteringController(Controller):
    path = "/projects"
    guards = [auth_guard]  # noqa: RUF012
    include_in_schema = False  # pages, not the API: /docs is the API's

    @get("/{project_id:uuid}/filtering/")
    @inject
    async def filtering(
        self,
        sidebar: FromDishka[Sidebar],
        user: FromDishka[User],
        project: FromDishka[Project],
        stats_service: FromDishka[AsyncStatsService],
        range_key: RangeKey = "",
        remembered: RememberedRange = "",
        start: FromQuery[str] = "",
        end: FromQuery[str] = "",
        # A count, as text: Litestar doesn't see `FromQuery` through `int | None`.
        reapplied: FromQuery[str] = "",
        left_out: FromQuery[str] = "",
        everywhere: FromQuery[str] = "",
        spam: FromQuery[str] = "",
    ) -> Template:
        """Visits left out of the reports, by reason, with a sample.
        `reapplied` is how many visits re-applying the rules just changed;
        `left_out`, the network just left out (`everywhere`: of every project);
        `spam`, the referrer just added to the spam list."""
        now = stats_service.now
        tz = ZoneInfo(user.timezone)
        choice = await choose_range(
            stats_service.session,
            [project],
            range_key or remembered,
            tz,
            now,
            start,
            end,
        )
        report = await stats_service.get_filtering(project, choice.period)
        context = {
            "user": user,
            "sidebar": sidebar,
            "project": project,
            "report": report,
            "reapplied": int(reapplied) if reapplied.isdigit() else None,
            "network_left_out": left_out if re.fullmatch(r"AS\d+", left_out) else "",
            "everywhere": bool(everywhere),
            "spam_added": spam if re.fullmatch(r"[a-z0-9.-]+", spam) else "",
            "looks_like_hosting": looks_like_hosting,
            **range_context(choice, now, start, end),
        }
        return Template("projects/filtering.html", context=context)

    @post("/{project_id:uuid}/filtering/reapply/")
    @inject
    async def reapply(
        self,
        user: FromDishka[User],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
        data: Annotated[RangeForm, FormBody],
    ) -> Redirect:
        """Classify again the visits started since the displayed period's
        start, with today's rules (network, country and referrer)."""
        return await back_after_reapplying(db, user, project, data)

    @post("/{project_id:uuid}/filtering/networks/")
    @inject
    async def leave_out_network(
        self,
        user: FromDishka[User],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
        data: Annotated[LeaveOutForm, FormBody],
    ) -> Redirect:
        """Leave a hosting network out of this project's reports or, for an
        administrator, of every project's; then re-apply the rules to the
        displayed period, so that the page shows the result."""
        try:
            asn = parse_asn(data.asn)
        except FormError as e:
            raise ClientException(detail=str(e)) from e
        if data.everywhere:
            if not user.is_superuser:
                raise PermissionDeniedException(detail="For administrators only")
            await add_hosting_network(db, asn, data.org)
        else:
            project.excluded_asns = parse_asns(f"{project.excluded_asns}, {asn}")
        await db.flush()
        params = {"left_out": f"AS{asn}"}
        if data.everywhere:
            params["everywhere"] = "1"
        return await back_after_reapplying(db, user, project, data, **params)

    @post("/{project_id:uuid}/filtering/referrers/", guards=[superuser_guard])
    @inject
    async def mark_spam(
        self,
        user: FromDishka[User],
        project: FromDishka[Project],
        db: FromDishka[AsyncSession],
        data: Annotated[SpamForm, FormBody],
    ) -> Redirect:
        """Add a referrer to the instance's spam list, which leaves it out of
        every project's reports; then re-apply the rules to the displayed
        period, so that the page shows the result."""
        try:
            domain = parse_domain(data.domain)
        except FormError as e:
            raise ClientException(detail=str(e)) from e
        await add_spam_referrer(db, domain)
        await db.flush()
        return await back_after_reapplying(db, user, project, data, spam=domain)
