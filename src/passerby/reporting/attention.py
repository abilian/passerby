"""What needs a look: the problems the bell in the top bar counts and its
page lists.

Each rule reads a project's figures from `AsyncStatsService.get_overview`.
The thresholds are guesses to tune with use, not settings.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Literal
from zoneinfo import ZoneInfo

from sqlalchemy import select

from passerby.liveness.models import Incident, LivenessCheck
from passerby.liveness.status import latest_check
from passerby.projects.models import Site, UnclaimedHost
from passerby.reporting.models import Dismissal
from passerby.reporting.periods import Period
from passerby.text import num, when

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession

    from passerby.accounts.models import User
    from passerby.projects.models import Project
    from passerby.reporting.stats import AsyncStatsService, Overview

Tone = Literal["danger", "warning", "info"]
Kind = Literal[
    "silence",
    "drop",
    "spike",
    "surge",
    "not-found",
    "down",
    "certificate",
    "domain",
]

# A project with no counted visit for this long has probably lost its tracker.
# Past the second limit it isn't news any more: the project is abandoned, and
# wants archiving rather than a warning every day.
SILENCE = timedelta(days=2)
SILENCE_FORGOTTEN = timedelta(days=30)
# Traffic down by at least this share, from at least this many visits.
DROP_PCT = 50
DROP_MIN_VISITS = 20
# The last day's visits, this many times a day of the week before, and at
# least this many: a post shared widely, a mention in the press.
SPIKE_TIMES = 3
SPIKE_MIN_VISITS = 50
# Visits left out (bots, hosting networks, spam, blocked countries): up by at
# least this much on the period before, and at least this many. A share of
# visits left out says nothing: most sites get as many bots as people.
SURGE_UP_PCT = 100
SURGE_MIN_VISITS = 20
# An address marked not found, viewed this often: a broken link to fix.
NOT_FOUND_VIEWS = 10
# How long "Dismiss all" hides the problems it dismissed. One still there
# after that shows again.
DISMISS_FOR = timedelta(days=7)
# The period the problems are judged on, against the one before.
WATCHED = timedelta(days=7)
# A watched site's certificate expiring within this is a warning; its domain
# name, renewed by hand more often than a certificate, earlier.
CERT_WARNING = timedelta(days=14)
DOMAIN_WARNING = timedelta(days=30)


@dataclass(frozen=True)
class Problem:
    kind: Kind
    tone: Tone
    title: str
    detail: str
    site: str = ""  # the hostname, for a problem of one site (down, certificate)

    def key(self, project_id: object) -> str:
        """What a dismissal of this problem records."""
        key = f"{project_id}:{self.kind}"
        return f"{key}:{self.site}" if self.site else key


def project_problems(figures: Overview, now: datetime, tz: str) -> list[Problem]:
    """A project's problems, the most serious first."""
    problems = []
    last_seen = figures.last_seen
    silent = False
    if last_seen is not None and SILENCE <= now - last_seen < SILENCE_FORGOTTEN:
        silent = True
        days = (now - last_seen).days
        problems.append(
            Problem(
                "silence",
                "danger",
                f"No traffic for {days} days",
                f"Tracker removed or broken? Last visit {when(last_seen, tz)}",
            )
        )

    visits, before = figures.visits, figures.previous.visits
    if (
        not silent
        and before >= DROP_MIN_VISITS
        and visits * 100 <= before * (100 - DROP_PCT)
    ):
        drop = round((before - visits) * 100 / before)
        problems.append(
            Problem(
                "drop",
                "warning",
                f"Traffic down {drop}%",
                f"{num(visits)} visits, against {num(before)} in the period before",
            )
        )

    day, usual = figures.last_day, figures.week_before / 7
    if day >= SPIKE_MIN_VISITS and day >= usual * SPIKE_TIMES:
        problems.append(
            Problem(
                "spike",
                "info",
                f"Traffic {day / usual:.0f}\u00d7 the usual" if usual else "Traffic up",
                f"{num(day)} visits in the last 24 hours, against "
                + (f"{num(round(usual))} a day" if usual else "none")
                + " in the week before",
            )
        )

    excluded, excluded_before = figures.excluded, figures.prev_excluded
    if excluded >= SURGE_MIN_VISITS and excluded * 100 >= excluded_before * (
        100 + SURGE_UP_PCT
    ):
        if excluded_before:
            rise = round((excluded - excluded_before) * 100 / excluded_before)
            title = f"Left out up {rise}%"
            compared = f"against {num(excluded_before)} in the period before"
        else:
            title, compared = "Visits left out", "none in the period before"
        detail = f"{num(excluded)} visits left out, {compared}"
        if network := figures.top_excluded_network:
            asn, org, _ = network
            detail += f"; mostly AS{asn} ({org})" if org else f"; mostly AS{asn}"
        problems.append(Problem("surge", "info", title, detail))

    if broken := [
        (path, views) for path, views in figures.not_found if views >= NOT_FOUND_VIEWS
    ]:
        path, views = broken[0]
        title = (
            f"{path} not found"
            if len(broken) == 1
            else f"{len(broken)} addresses not found"
        )
        problems.append(
            Problem(
                "not-found",
                "warning",
                title,
                f"{num(views)} views of {path}; the report's Not found card says "
                "which links lead there",
            )
        )
    return problems


def unclaimed_key(hostname: str) -> str:
    """What a dismissal of an unclaimed hostname records."""
    return f"unclaimed:{hostname}"


def worst(problems: list[Problem]) -> int:
    """For sorting: 0 for a danger, 1 for a warning, 2 for anything else."""
    tones = {problem.tone for problem in problems}
    return 0 if "danger" in tones else 1 if "warning" in tones else 2


async def dismissed(db: AsyncSession, user: User, now: datetime) -> set[str]:
    """The keys of the problems the user dismissed less than DISMISS_FOR
    ago (Problem.key, unclaimed_key)."""
    return set(
        await db.scalars(
            select(Dismissal.key).where(
                Dismissal.user_id == user.id, Dismissal.created_at > now - DISMISS_FOR
            )
        )
    )


@dataclass(frozen=True)
class Attention:
    """What needs the user's look: their projects' problems, the worst
    first, and for staff, the hostnames no project claims. Dismissed ones
    are left out."""

    problems: list[tuple[Project, Problem]]
    unclaimed: list[UnclaimedHost]

    @property
    def count(self) -> int:
        """What the bell shows: each problem, and the unclaimed hostnames as
        one."""
        return len(self.problems) + bool(self.unclaimed)

    @property
    def unclaimed_keys(self) -> list[str]:
        return [unclaimed_key(host.hostname) for host in self.unclaimed]

    @property
    def keys(self) -> list[str]:
        """Every key shown, for "Dismiss all"."""
        problems = [problem.key(project.id) for project, problem in self.problems]
        return problems + self.unclaimed_keys


async def find_attention(
    stats: AsyncStatsService,
    user: User,
    owned: Sequence[Project],
    *,
    is_staff: bool,
    overview: Mapping[UUID, Overview] | None = None,
) -> Attention:
    """What needs the user's look over the last WATCHED, now, in the active
    projects they set up: those of one they only read aren't theirs to fix.
    `overview`, of those projects over that period compared with the one
    before, if the caller has it already."""
    db, now = stats.session, stats.now
    if overview is None:
        overview = await stats.get_overview(
            owned, Period.last(WATCHED, now), ZoneInfo(user.timezone)
        )
    hidden = await dismissed(db, user, now)
    found = [
        (project, problem)
        for project in owned
        for problem in project_problems(overview[project.id], now, user.timezone)
    ] + await site_problems(db, owned, now, user.timezone)
    found = [pair for pair in found if pair[1].key(pair[0].id) not in hidden]
    found.sort(key=lambda pair: worst([pair[1]]))
    unclaimed = (
        [
            host
            for host in await db.scalars(
                select(UnclaimedHost).order_by(UnclaimedHost.hits.desc())
            )
            if unclaimed_key(host.hostname) not in hidden
        ]
        if is_staff
        else []
    )
    return Attention(found, unclaimed)


async def site_problems(
    db: AsyncSession, owned: Sequence[Project], now: datetime, tz: str
) -> list[tuple[Project, Problem]]:
    """The watched sites that are down, whose certificate expires within
    CERT_WARNING, as their latest check found, or whose domain name expires
    within DOMAIN_WARNING, as its registry said (passerby.liveness)."""
    projects = {project.id: project for project in owned}
    # The sites the worker checks: one no longer watched keeps its incident
    # until the next round of checks ends it.
    watched = (
        Site.project_id.in_(projects),
        Site.liveness_url != "",
        Site.archived_at.is_(None),
    )
    down = await db.execute(
        select(Site, Incident)
        .join(Incident, Incident.site_id == Site.id)
        .where(*watched, Incident.ended_at.is_(None))
    )
    found = [
        (
            projects[site.project_id],
            Problem(
                "down",
                "danger",
                f"{site.hostname} is down",
                f"Since {when(incident.started_at, tz)}: {incident.reason}",
                site=site.hostname,
            ),
        )
        for site, incident in down.tuples()
    ]
    expiring = await db.execute(
        select(Site, LivenessCheck.cert_expires_at)
        .join(LivenessCheck, LivenessCheck.site_id == Site.id)
        .where(
            *watched,
            # The latest reading: a check that couldn't read the certificate
            # (the site down a moment) leaves it as it was.
            LivenessCheck.checked_at == latest_check(LivenessCheck, with_cert=True),
            LivenessCheck.cert_expires_at < now + CERT_WARNING,
        )
    )
    for site, expires in expiring.tuples():
        assert expires is not None  # the query compares it: it has one
        days = max(0, (expires - now).days)
        found.append((
            projects[site.project_id],
            Problem(
                "certificate",
                "warning",
                f"{site.hostname}: certificate expires in {days} days",
                f"On {when(expires, tz)}; renew it, or browsers will refuse the site",
                site=site.hostname,
            ),
        ))  # fmt: skip
    expiring_domains = await db.scalars(
        select(Site).where(*watched, Site.domain_expires_at < now + DOMAIN_WARNING)
    )
    for site in expiring_domains:
        assert site.domain_expires_at is not None  # compared: it has one
        days = max(0, (site.domain_expires_at - now).days)
        found.append((
            projects[site.project_id],
            Problem(
                "domain",
                "warning",
                f"{site.hostname}: domain name expires in {days} days",
                f"On {when(site.domain_expires_at, tz)}, as its registry says; "
                "renew it, or the site goes",
                site=site.hostname,
            ),
        ))  # fmt: skip
    return found
