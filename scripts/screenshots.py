"""The screenshots of the docs and the README, on the demo's made-up data:
`make screenshots`, after a change of the interface, then look at them.

In a temporary directory: a SQLite database with the demo's projects and
their 90 days (a few minutes), a team in the demo's organization, then the
app alone (uvicorn, without the jobs) and a headless Chromium, signed in by
the demo's link. The shell's settings and the checkout's .env are left out:
the settings are read from the environment this script sets, in a directory
without a .env.
"""

from __future__ import annotations

import asyncio
import os
import random
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import timedelta
from pathlib import Path

from alembic import command
from playwright.async_api import async_playwright
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from passerby.accounts.roles import MemberRole, Permission
from passerby.accounts.users import create_user
from passerby.config import get_settings
from passerby.db import alembic_config, load_models, utcnow
from passerby.demo import traffic
from passerby.organizations.access import Access
from passerby.organizations.members import Members

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs/src/images/screenshots"
SIZE = {"width": 1280, "height": 800}
# The made-up agency that runs the demo's three sites, and its team.
AGENCY = "Lakeside Studio"
TEAM = (
    ("ines.moreau@example.com", MemberRole.EDITOR),
    ("tom.berger@example.com", MemberRole.VIEWER),
)
INVITED = "sam.okafor@example.com"
SEED = 2026  # the same visits at each run, relative to the day it runs
# "Online now": the visits of the last minutes, this many times over, as at
# a busy moment.
BUSY = 3


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("localhost", 0))
        return s.getsockname()[1]


def settle(env: dict[str, str]) -> None:
    """This process's settings, and the server's, are the screenshots'."""
    for name in ("DEBUG", "TEST_DATABASE_URL", "GEOIP_DIR", "SMTP_HOST"):
        os.environ.pop(name, None)
    os.environ.update(env)


async def fill() -> tuple[str, str]:
    """The demo's projects with their history, and a team; the shop's id
    and the organization's."""
    load_models()
    settings = get_settings()
    traffic.PAUSE = 0  # nothing else writes
    engine = create_async_engine(settings.async_database_url)
    async with AsyncSession(engine) as db:
        owner = await traffic.demo_owner(db)
        rng = random.Random(SEED)  # noqa: S311 - made-up visits: nothing secret
        await traffic.seed(db, settings, owner, utcnow(), traffic.DAYS, rng)
        owner = await traffic.demo_owner(db)  # the fill let go of it
        own, *_ = await Access(db).organizations(owner, Permission.CREATE)
        organization = own.id
        members = Members(db, settings)
        await members.rename(own, AGENCY, by=owner)
        for email, role in TEAM:
            token = await members.invite(own, email, role, by=owner)
            await members.accept(token, await create_user(db, email, None))
        await members.invite(own, INVITED, MemberRole.VIEWER, by=owner)
        now = utcnow()
        for minutes in range(4, -1, -1):
            for _ in range(BUSY):
                await traffic.live(db, settings, now - timedelta(minutes=minutes), rng)
        await db.commit()
        shop = await db.scalar(traffic.SHOP)
    await engine.dispose()
    return str(shop), organization


def serve(port: int) -> subprocess.Popen[bytes]:
    """The app alone, until /health answers."""
    server = subprocess.Popen(  # noqa: S603 - our own interpreter and app
        [
            sys.executable,
            "-m",
            "uvicorn",
            "asgi:app",
            "--app-dir",
            str(ROOT),
            "--host",
            "localhost",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ]
    )
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"http://localhost:{port}/health"):
                return server
        except OSError:
            time.sleep(0.2)
    server.kill()
    msg = "The app didn't answer within a minute."
    raise RuntimeError(msg)


async def shoot(base: str, shop: str, organization: str) -> None:
    """Each page, or a part of it, as a signed-in owner sees it; then the
    share link's report, as anyone does."""
    # A name, the page, and the part of it shown (the window, or an element).
    owner = (
        ("overview", "/dashboard/", "main"),  # the chart, then the list
        ("report", f"/projects/{shop}/", None),
        ("uptime", f"/projects/{shop}/", "#uptime"),
        ("attention", "/attention/", "main .abl-card"),
        ("excluded", f"/projects/{shop}/filtering/", None),
        ("members", f"/members/{organization}/", None),
    )
    anyone = (("share", f"/share/{traffic.SHARE_TOKEN}/", None),)
    OUT.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        for shots, sign_in in ((owner, True), (anyone, False)):
            context = await browser.new_context(viewport=SIZE, device_scale_factor=2)
            page = await context.new_page()
            if sign_in:
                await page.goto(base + traffic.sign_in_path(get_settings()))
            for name, path, part in shots:
                await page.goto(base + path, wait_until="networkidle")
                await page.evaluate("document.fonts.ready")
                target = page.locator(part) if part else page
                await target.screenshot(path=OUT / f"{name}.png")
                print(f"{name}.png: {path}")
            await context.close()
        await browser.close()


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="screenshots-") as work:
        os.chdir(work)  # no .env here
        take(Path(work))
        os.chdir(ROOT)
    print(f"In {OUT.relative_to(ROOT)}")


def take(work: Path) -> None:
    port = free_port()
    settle(
        {
            "DATABASE_URL": f"sqlite:///{work}/demo.sqlite3",
            "SECRET_KEY": secrets.token_urlsafe(48),
            "DEMO": "true",
            "PUBLIC_URL": f"http://localhost:{port}",
        }
    )
    command.upgrade(alembic_config(), "head")
    print("The demo's 90 days: a few minutes")
    shop, organization = asyncio.run(fill())
    server = serve(port)
    try:
        asyncio.run(shoot(f"http://localhost:{port}", shop, organization))
    finally:
        server.terminate()
        server.wait()


if __name__ == "__main__":
    main()
