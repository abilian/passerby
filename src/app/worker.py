"""The worker: the jobs that run on their own schedule, in one process, beside
the web app (on Hop3, the `worker` worker). See `abilian-analytics worker`."""

from __future__ import annotations

import asyncio
import sys
import traceback
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from datetime import timedelta


@dataclass(frozen=True)
class Job:
    """Something the worker runs at start, then every `every`."""

    name: str
    every: timedelta
    run: Callable[[], Awaitable[None]]


async def keep_running(job: Job) -> None:
    """Run a job at its interval, without end. A failure is reported and the
    job runs again at its next turn: one job's trouble (a site down, a mail
    server away) must not stop the others."""
    while True:
        try:
            await job.run()
        except Exception:  # noqa: BLE001 - reported, then retried: the worker's whole point
            print(f"error: job {job.name} failed:", file=sys.stderr)
            traceback.print_exc()
        sys.stdout.flush()
        sys.stderr.flush()
        await asyncio.sleep(job.every.total_seconds())


async def work(jobs: list[Job]) -> None:
    """Run every job, each at its own interval, until stopped."""
    await asyncio.gather(*(keep_running(job) for job in jobs))
