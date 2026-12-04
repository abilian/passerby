"""Administration commands: `passerby <command> ...`."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import inspect
import os
import random
import sys
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from myxo.cli import main as myxo_main
from myxo.layout import discover, load_layout
from myxo.runtime import migrate
from neozen.core.organizations import APPLICATION
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from passerby.accounts.models import (
    User,
    normalize_email,
    user_with_email,
    users_by_email,
)
from passerby.accounts.roles import Permission
from passerby.accounts.sessions import Sessions
from passerby.accounts.tokens import Tokens
from passerby.accounts.users import UserError, create_user, generated_password
from passerby.config import get_settings
from passerby.db import alembic_config, load_models, schema_is_current, utcnow
from passerby.demo.traffic import (
    DAYS,
    OWNER_EMAIL,
    SHARE_TOKEN,
    DemoError,
    demo_owner,
    seed,
)
from passerby.housekeeping.reapply import reapply_rules
from passerby.housekeeping.retention import purge
from passerby.imports.base import DumpError
from passerby.imports.csvfile import CsvImporter
from passerby.imports.matomo import MatomoImporter
from passerby.imports.umami import UmamiImporter
from passerby.organizations.access import Access
from passerby.projects.icons import IconFetcher, icon_client
from passerby.projects.models import Project
from passerby.tracking.geoip import GeoIPUpdateError
from passerby.worker import update_geoip

if TYPE_CHECKING:
    from collections import Counter
    from collections.abc import Sequence

    from passerby.filtering.models import ExcludedReason


# The app's processes, for Myxo: in the package, for `serve` and `db upgrade`.
LAYOUT = Path(__file__).with_name("layout.toml")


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
    user = await session.scalar(user_with_email(email))
    if user is None:
        msg = f"No user with email {email}: `passerby user list` lists them"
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
    try:
        user = await create_user(
            session,
            args.email,
            None,
            username=args.username or "",
            superuser=args.superuser,
        )
    except UserError as e:
        raise CommandError(str(e)) from e
    # Asked once the account can be made: a refused email asks for nothing.
    password = new_password(args)
    user.set_password(password)
    print(f"Created user {user.email}")
    print_generated(args, password)


def user_role(user: User) -> str:
    if user.is_superuser:
        return "superuser"
    return "staff" if user.is_staff else "user"


async def user_list(session: AsyncSession, args: argparse.Namespace) -> None:
    """Every account, by email: its username, role, whether it can sign in,
    and when it was created (UTC)."""
    users = list(await session.scalars(users_by_email()))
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
    await Sessions(session, get_settings()).end_all(user)
    print(f"Password updated for {user.email}; its sessions are ended")
    print_generated(args, password)


async def token_issue(session: AsyncSession, args: argparse.Namespace) -> None:
    if args.days < 1:
        msg = f"--days wants a number of days, 1 or more, not {args.days}"
        raise CommandError(msg)
    user = await _get_user(session, args.email)
    print(
        await Tokens(session).issue(
            user, days=args.days, writes=args.write, by=APPLICATION
        )
    )


async def purge_data(session: AsyncSession, args: argparse.Namespace) -> None:
    days = get_settings().excluded_retention_days
    purged = await purge(session, utcnow(), days)
    print(
        f"Deleted {purged.visits} visits, {purged.events} events, "
        f"{purged.unclaimed_hosts} unclaimed hostnames"
    )


async def demo_seed(session: AsyncSession, args: argparse.Namespace) -> None:
    """The demo's projects, in the owner's organization, with their history."""
    if args.owner:
        owner = await _get_user(session, args.owner)
    else:
        owner = await demo_owner(session)
    settings = get_settings()
    rng = random.Random()  # noqa: S311 - made-up visits: nothing secret
    try:
        visits = await seed(session, settings, owner, utcnow(), args.days, rng)
    except DemoError as e:
        raise CommandError(str(e)) from e
    print(f"{visits} visits over {args.days} days")
    if settings.public_url:
        print(f"The demo's share link: {settings.public_url}/share/{SHARE_TOKEN}/")
    else:
        print(f"The demo's share link: /share/{SHARE_TOKEN}/ on the app's address.")
        print("Without PUBLIC_URL, no site is monitored.")


async def import_history(session: AsyncSession, args: argparse.Namespace) -> None:
    owner = await _get_user(session, args.owner)
    organizations = await Access(session).organizations(owner, Permission.CREATE)
    if not organizations:
        msg = f"{owner.email} may create projects in no organization"
        raise CommandError(msg)
    importer = args.importer(session, Path(args.dump), organizations[0].id)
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


def add_db_parser(commands: argparse._SubParsersAction) -> None:
    db = commands.add_parser("db", help="the database's schema")
    db_commands = db.add_subparsers(required=True, metavar="action")
    upgrade = db_commands.add_parser(
        "upgrade", help="bring the schema up to date, before each start"
    )
    upgrade.set_defaults(handler=db_upgrade, database=False)


def add_serve_parser(commands: argparse._SubParsersAction) -> None:
    serve_command = commands.add_parser(
        "serve", help="run the web app and the background jobs, on HOST:PORT"
    )
    serve_command.add_argument("--host", help="default: HOST, or 127.0.0.1")
    serve_command.add_argument("--port", type=int, help="default: PORT, or 5000")
    serve_command.set_defaults(handler=serve, database=False)


def add_demo_parser(commands: argparse._SubParsersAction) -> None:
    demo = commands.add_parser("demo", help="made-up traffic, for a demo")
    demo_commands = demo.add_subparsers(required=True, metavar="action")
    demo_create = demo_commands.add_parser(
        "seed",
        help="create made-up projects with their history; DEMO=true adds visits",
    )
    demo_create.add_argument(
        "--owner",
        metavar="EMAIL",
        help=f"whose organization gets the projects (default: {OWNER_EMAIL}, "
        "made without a password if missing)",
    )
    demo_create.add_argument(
        "--days", type=int, default=DAYS, help=f"of history (default: {DAYS})"
    )
    demo_create.set_defaults(handler=demo_seed)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="passerby")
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
    issue.add_argument(
        "--write",
        action="store_true",
        help="a token that writes too: imports history, adds notes",
    )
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
        (
            CsvImporter,
            "a CSV file of page views or daily figures, from any tool",
            "our tracker, Umami or Matomo",
        ),
    ):
        source = sources.add_parser(importer.source, help=f"from {dump}")
        source.add_argument("dump", help="the dump file, gzipped or not")
        source.add_argument(
            "--owner",
            required=True,
            metavar="EMAIL",
            help="whose organization gets the projects created for the tool's websites",
        )
        source.add_argument(
            "--dry-run", action="store_true", help="report what would be imported"
        )
        source.set_defaults(handler=import_history, importer=importer, before=before)

    add_demo_parser(commands)
    add_db_parser(commands)
    add_serve_parser(commands)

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

    return parser


async def db_upgrade(args: argparse.Namespace) -> None:
    """Bring the schema up to date: NeoZen's tables, the app's (Alembic's, in
    a thread, as they run an event loop of their own), then Myxo's."""
    from alembic import command  # noqa: PLC0415 - logs a line per plugin on import

    await asyncio.to_thread(command.upgrade, alembic_config(), "head")
    available = discover()
    await migrate(load_layout(LAYOUT, available), available)


def serve(args: argparse.Namespace) -> None:
    """Run the app's process until stopped, as `myxo serve` does. The layout
    reads where to listen from HOST and PORT."""
    for name, value in (("HOST", args.host), ("PORT", args.port)):
        if value is not None:
            os.environ[name] = str(value)
    myxo_main(["serve", str(LAYOUT)])


async def geoip_update(args: argparse.Namespace) -> None:
    """Download the databases (only stale ones, with `--max-age`)."""
    max_age = timedelta(days=args.max_age) if args.max_age is not None else None
    try:
        updated = await update_geoip(max_age)
    except GeoIPUpdateError as e:
        raise CommandError(str(e)) from e
    for kind, source in updated:
        print(f"{kind}: {source}")


async def run(args: argparse.Namespace) -> None:
    """Run one command, committed if it succeeds."""
    engine = create_async_engine(get_settings().async_database_url)
    try:
        async with engine.connect() as connection:
            if not await connection.run_sync(schema_is_current):
                msg = (
                    "The database schema is out of date. "
                    "Run `passerby db upgrade` first."
                )
                raise CommandError(msg)
        # Closed without a commit, the session rolls back. A command may
        # commit on the way (demo seed, a day at a time).
        async with AsyncSession(engine) as session:
            await args.handler(session, args)
            await session.commit()
    finally:
        await engine.dispose()


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    load_models()
    try:
        get_settings()
    except ValidationError as e:
        for error in e.errors():
            # A check of several settings has no name: its message names them.
            name = ".".join(map(str, error["loc"]))
            message = error["msg"].removeprefix("Value error, ")
            print(
                f"error: {name}: {message}" if name else f"error: {message}",
                file=sys.stderr,
            )
        return 1
    try:
        if not inspect.iscoroutinefunction(args.handler):
            # serve: Myxo runs its own event loop, and takes the signals,
            # which only the main thread can.
            args.handler(args)
        elif getattr(args, "database", True):
            asyncio.run(run(args))
        else:
            asyncio.run(args.handler(args))
    except CommandError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
