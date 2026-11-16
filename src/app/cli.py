"""Administration commands: `abilian-analytics <command> ...`."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import sys
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.accounts.models import User, normalize_email
from app.accounts.users import UserError, create_user, generated_password
from app.alerts.reports import send_reports
from app.alerts.send import Sender, send_alerts, send_incidents
from app.config import get_settings
from app.db import load_models, schema_is_current, utcnow
from app.housekeeping.reapply import reapply_rules
from app.housekeeping.retention import purge
from app.imports.base import DumpError
from app.imports.matomo import MatomoImporter
from app.imports.umami import UmamiImporter
from app.liveness.checks import TIMEOUT as LIVENESS_TIMEOUT, check_sites
from app.projects.icons import IconFetcher, icon_client
from app.projects.models import Project
from app.reporting.stats import AsyncStatsService
from app.tracking.geoip import (
    KINDS,
    GeoIPUpdateError,
    needs_update,
    update_database,
)
from app.worker import Job, work

if TYPE_CHECKING:
    from collections import Counter
    from collections.abc import AsyncGenerator, Sequence

    from app.filtering.models import ExcludedReason


class CommandError(Exception):
    """A command could not complete; the message is shown to the user."""


def read_password() -> str:
    """Prompt twice on a terminal; read one line from stdin otherwise."""
    if not sys.stdin.isatty():
        password = sys.stdin.readline().rstrip("\n")
    else:
        password = getpass.getpass("Password: ")
        if getpass.getpass("Again: ") != password:
            msg = "Passwords don't match"
            raise CommandError(msg)
    if not password:
        msg = "Empty password"
        raise CommandError(msg)
    return password


async def _get_user(session: AsyncSession, email: str) -> User:
    email = normalize_email(email)
    user = await session.scalar(select(User).where(User.email == email))
    if user is None:
        msg = f"No user with email {email}"
        raise CommandError(msg)
    return user


def new_password(args: argparse.Namespace) -> str:
    """A generated password with --generate (for a session without a
    terminal, such as a remote command); one read otherwise."""
    return generated_password() if args.generate else read_password()


def print_generated(args: argparse.Namespace, password: str) -> None:
    if args.generate:
        print(f"Password (shown once, change it on the account page): {password}")


async def user_create(session: AsyncSession, args: argparse.Namespace) -> None:
    password = new_password(args)
    try:
        user = await create_user(
            session,
            args.email,
            password,
            username=args.username or "",
            superuser=args.superuser,
        )
    except UserError as e:
        raise CommandError(str(e)) from e
    print(f"Created user {user.email}")
    print_generated(args, password)


def user_role(user: User) -> str:
    if user.is_superuser:
        return "superuser"
    return "staff" if user.is_staff else "user"


async def user_list(session: AsyncSession, args: argparse.Namespace) -> None:
    """Every account, by email: its username, role, whether it can sign in,
    and when it was created (UTC)."""
    users = list(await session.scalars(select(User).order_by(User.email)))
    rows = [
        (
            user.email,
            user.username,
            user_role(user),
            "active" if user.is_active else "inactive",
            f"{user.created_at:%Y-%m-%d}",
        )
        for user in users
    ]
    widths = [max(len(cell) for cell in column) for column in zip(*rows, strict=True)]
    for row in rows:
        cells = (cell.ljust(width) for cell, width in zip(row, widths, strict=True))
        print("  ".join(cells).rstrip())
    print(f"{len(rows)} user{'s' if len(rows) != 1 else ''}")


async def user_set_password(session: AsyncSession, args: argparse.Namespace) -> None:
    user = await _get_user(session, args.email)
    password = new_password(args)
    user.set_password(password)
    print(f"Password updated for {user.email}")
    print_generated(args, password)


async def token_issue(session: AsyncSession, args: argparse.Namespace) -> None:
    user = await _get_user(session, args.email)
    token = user.generate_api_token(expires_in_days=args.days)
    print(token)


async def purge_data(session: AsyncSession, args: argparse.Namespace) -> None:
    days = get_settings().excluded_retention_days
    purged = await purge(session, utcnow(), days)
    print(
        f"Deleted {purged.visits} visits, {purged.events} events, "
        f"{purged.unclaimed_hosts} unclaimed hostnames"
    )


async def import_history(session: AsyncSession, args: argparse.Namespace) -> None:
    owner = await _get_user(session, args.owner)
    importer = args.importer(session, Path(args.dump), owner)
    # The importer reads the file synchronously: fine in a one-off command.
    try:
        report = await importer.run(dry_run=args.dry_run)
    except (DumpError, OSError) as e:
        raise CommandError(str(e)) from e

    if report.created_projects:
        print("Would create projects:" if args.dry_run else "Created projects:")
        for name, pattern in report.created_projects:
            print(f"  {name} ({pattern})")
    verb = "Would import" if args.dry_run else "Imported"
    print(f"{verb} {report.visits} visits, {report.events} events")
    print_counts(report.by_hostname)
    if report.after_cutoff:
        print(f"Skipped, recorded by {args.before}:")
        print_counts(report.after_cutoff)
    if report.unclaimed:
        print("Skipped, no project claims these hostnames:")
        print_counts(report.unclaimed)


async def _projects(session: AsyncSession, name_or_id: str | None) -> list[Project]:
    """Every project, or the one named (by name or id)."""
    projects = list(await session.scalars(select(Project).order_by(Project.name)))
    if not name_or_id:
        return projects
    projects = [p for p in projects if name_or_id in {p.name, str(p.id)}]
    if len(projects) != 1:
        found = "No" if not projects else "More than one"
        msg = f"{found} project named {name_or_id!r}; use its id"
        raise CommandError(msg)
    return projects


async def rules_reapply(session: AsyncSession, args: argparse.Namespace) -> None:
    projects = await _projects(session, args.project)
    since = None
    if args.since:
        try:
            since = datetime.combine(date.fromisoformat(args.since), time(), tzinfo=UTC)
        except ValueError as e:
            msg = f"--since wants a date (YYYY-MM-DD), not {args.since!r}"
            raise CommandError(msg) from e

    changes = await reapply_rules(session, projects, since)
    if not changes:
        print("No visit changed")
    for (old, new), count in changes.most_common():
        print(f"{count} visits: {_reason(old)} -> {_reason(new)}")


async def icons_fetch(session: AsyncSession, args: argparse.Namespace) -> None:
    """Fetch the projects' favicons; an uploaded icon stays."""
    async with icon_client() as client:
        fetcher = IconFetcher(client)
        for project in await _projects(session, args.project):
            if project.icon_uploaded:
                print(f"{project.name}: keeps its uploaded icon")
                continue
            await fetcher.refresh(project)
            found = project.icon_type or "no favicon found"
            print(f"{project.name}: {found}")


def _reason(reason: ExcludedReason | None) -> str:
    return reason.value if reason else "counted"


def print_counts(counts: Counter[str], limit: int = 15) -> None:
    """Event counts per hostname, the largest first, the tail summed up."""
    ranked = counts.most_common()
    for hostname, count in ranked[:limit]:
        print(f"  {hostname or '(none)'}: {count} events")
    if rest := ranked[limit:]:
        total = sum(count for _, count in rest)
        print(f"  … and {len(rest)} more hostnames: {total} events")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="abilian-analytics")
    commands = parser.add_subparsers(required=True, metavar="command")

    user = commands.add_parser("user", help="manage users")
    user_commands = user.add_subparsers(required=True, metavar="action")

    create = user_commands.add_parser("create", help="create a user")
    create.add_argument("email")
    create.add_argument("--username", help="defaults to the email's local part")
    create.add_argument("--superuser", action="store_true")
    create.set_defaults(handler=user_create)

    listing = user_commands.add_parser("list", help="list the users")
    listing.set_defaults(handler=user_list)

    set_password = user_commands.add_parser("set-password", help="reset a password")
    set_password.add_argument("email")
    set_password.set_defaults(handler=user_set_password)

    for command in (create, set_password):
        command.add_argument(
            "--generate",
            action="store_true",
            help="generate a password and print it, rather than ask for one",
        )

    token = commands.add_parser("token", help="manage API tokens")
    token_commands = token.add_subparsers(required=True, metavar="action")
    issue = token_commands.add_parser("issue", help="issue a token, print it once")
    issue.add_argument("email")
    issue.add_argument("--days", type=int, default=365)
    issue.set_defaults(handler=token_issue)

    purge_command = commands.add_parser(
        "purge", help="delete data past its retention period (also done daily)"
    )
    purge_command.set_defaults(handler=purge_data)

    rules = commands.add_parser("rules", help="traffic filtering rules")
    rules_commands = rules.add_subparsers(required=True, metavar="action")
    reapply = rules_commands.add_parser(
        "reapply",
        help="classify stored visits again (network, country and referrer rules)",
    )
    reapply.add_argument("--project", help="a project's name or id (default: all)")
    reapply.add_argument(
        "--since", metavar="DATE", help="only visits started since (YYYY-MM-DD)"
    )
    reapply.set_defaults(handler=rules_reapply)

    icons = commands.add_parser("icons", help="projects' icons")
    icons_commands = icons.add_subparsers(required=True, metavar="action")
    fetch = icons_commands.add_parser(
        "fetch", help="fetch the projects' favicons (uploaded icons stay)"
    )
    fetch.add_argument("--project", help="a project's name or id (default: all)")
    fetch.set_defaults(handler=icons_fetch)

    import_command = commands.add_parser("import", help="import history")
    sources = import_command.add_subparsers(required=True, metavar="source")
    for importer, dump, before in (
        (UmamiImporter, "an Umami PostgreSQL dump (pg_dump, plain SQL)", "our tracker"),
        (
            MatomoImporter,
            "a Matomo MySQL dump (mysqldump --hex-blob)",
            "our tracker or Umami",
        ),
    ):
        source = sources.add_parser(importer.source, help=f"from {dump}")
        source.add_argument("dump", help="the dump file, gzipped or not")
        source.add_argument(
            "--owner",
            required=True,
            metavar="EMAIL",
            help="who owns the projects created for the tool's websites",
        )
        source.add_argument(
            "--dry-run", action="store_true", help="report what would be imported"
        )
        source.set_defaults(handler=import_history, importer=importer, before=before)

    geoip = commands.add_parser("geoip", help="country and network databases")
    geoip_commands = geoip.add_subparsers(required=True, metavar="action")
    update = geoip_commands.add_parser(
        "update", help="download DB-IP's databases (the app reloads them)"
    )
    update.add_argument(
        "--max-age",
        type=int,
        metavar="DAYS",
        help="only those missing or downloaded more than DAYS days ago",
    )
    update.set_defaults(handler=geoip_update, database=False)
    keep = geoip_commands.add_parser(
        "keep-updated",
        help="update them now and every day, forever (a background worker)",
    )
    keep.set_defaults(handler=geoip_keep_updated, database=False)

    worker = commands.add_parser(
        "worker", help="run the background jobs, forever (GeoIP updates, …)"
    )
    worker.set_defaults(handler=run_worker, database=False)

    return parser


async def geoip_update(args: argparse.Namespace) -> None:
    max_age = timedelta(days=args.max_age) if args.max_age is not None else None
    await update_geoip(max_age)


async def update_geoip(max_age: timedelta | None) -> None:
    """Download the databases (only stale ones, with `max_age`)."""
    directory = get_settings().geoip_dir
    async with httpx.AsyncClient(
        timeout=60, follow_redirects=True, headers={"user-agent": "Abilian Analytics"}
    ) as client:
        for kind in KINDS:
            if max_age is not None and not needs_update(directory, kind, max_age):
                print(f"{kind}: up to date")
                continue
            try:
                url = await update_database(client, directory, kind, utcnow().date())
            except (GeoIPUpdateError, httpx.HTTPError) as e:
                msg = f"{kind}: {e}"
                raise CommandError(msg) from e
            print(f"{kind}: {url}")


# Daily checks; a file is downloaded again after a week, so a new monthly
# release arrives within a week of its publication.
KEEP_UPDATED_CHECK = timedelta(days=1)
KEEP_UPDATED_MAX_AGE = timedelta(days=7)


async def keep_geoip_updated() -> None:
    await update_geoip(KEEP_UPDATED_MAX_AGE)


# A failed download (db-ip.com down) is retried the next day; the databases
# in place keep serving meanwhile.
GEOIP_JOB = Job("geoip", KEEP_UPDATED_CHECK, keep_geoip_updated)
# The bell's rules are checked this often; a problem is posted when it appears.
ALERTS_EVERY = timedelta(minutes=5)
# What a webhook gets to answer.
WEBHOOK_TIMEOUT = 10


# Each watched site is checked this often (app.liveness).
LIVENESS_EVERY = timedelta(minutes=5)


@asynccontextmanager
async def transaction() -> AsyncGenerator[AsyncSession]:
    """A session for one run of a job, committed if the run succeeds."""
    engine = create_async_engine(get_settings().async_database_url)
    try:
        async with AsyncSession(engine) as session, session.begin():
            yield session
    finally:
        await engine.dispose()


async def post_alerts() -> None:
    now = utcnow()
    async with (
        transaction() as session,
        httpx.AsyncClient(timeout=WEBHOOK_TIMEOUT) as client,
    ):
        sender = Sender(client, get_settings(), now)
        await send_alerts(AsyncStatsService(session, now), sender)


async def check_liveness() -> None:
    now = utcnow()
    async with (
        transaction() as session,
        httpx.AsyncClient(
            timeout=LIVENESS_TIMEOUT,
            follow_redirects=True,
            headers={"user-agent": "Abilian Analytics liveness check"},
        ) as sites,
        httpx.AsyncClient(timeout=WEBHOOK_TIMEOUT) as hooks,
    ):
        changes = await check_sites(session, sites, now)
        await send_incidents(session, Sender(hooks, get_settings(), now), changes)


async def mail_reports() -> None:
    settings = get_settings()
    if not settings.sends_mail:
        return
    now = utcnow()
    async with transaction() as session, httpx.AsyncClient() as client:
        await send_reports(
            AsyncStatsService(session, now), Sender(client, settings, now)
        )


# Reports due are looked for this often; they go out from 7:00, local time.
REPORTS_EVERY = timedelta(minutes=15)

# What `abilian-analytics worker` runs.
JOBS = [
    GEOIP_JOB,
    Job("alerts", ALERTS_EVERY, post_alerts),
    Job("liveness", LIVENESS_EVERY, check_liveness),
    Job("reports", REPORTS_EVERY, mail_reports),
]


async def geoip_keep_updated(args: argparse.Namespace) -> None:
    """Never returns: the GeoIP job alone, for an instance that wants no
    other."""
    await work([GEOIP_JOB])


async def run_worker(args: argparse.Namespace) -> None:
    """Never returns: every job, each at its interval."""
    await work(JOBS)


async def run(args: argparse.Namespace) -> None:
    """Run one command in a transaction, committed only if it succeeds."""
    engine = create_async_engine(get_settings().async_database_url)
    try:
        async with engine.connect() as connection:
            if not await connection.run_sync(schema_is_current):
                msg = (
                    "The database schema is out of date. "
                    "Run `make db-upgrade` (or `alembic upgrade head`) first."
                )
                raise CommandError(msg)
        async with AsyncSession(engine) as session, session.begin():
            await args.handler(session, args)
    finally:
        await engine.dispose()


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    load_models()
    try:
        get_settings()
    except ValidationError as e:
        for error in e.errors():
            name = ".".join(map(str, error["loc"]))
            print(f"error: {name}: {error['msg']}", file=sys.stderr)
        return 1
    try:
        if getattr(args, "database", True):
            asyncio.run(run(args))
        else:
            asyncio.run(args.handler(args))
    except CommandError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
