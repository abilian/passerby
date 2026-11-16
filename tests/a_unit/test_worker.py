"""The worker: jobs at their intervals, a failing one leaving the others be."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest

from app.worker import Job, work

pytestmark = pytest.mark.anyio


async def test_jobs_run_at_their_intervals_and_survive_failures(capsys) -> None:
    runs = {"fast": 0, "slow": 0, "broken": 0}

    def counting(name: str, *, fails: bool = False):
        async def run() -> None:
            runs[name] += 1
            if fails:
                msg = "db-ip.com is down"
                raise RuntimeError(msg)

        return run

    jobs = [
        Job("fast", timedelta(milliseconds=10), counting("fast")),
        Job("slow", timedelta(milliseconds=100), counting("slow")),
        Job("broken", timedelta(milliseconds=10), counting("broken", fails=True)),
    ]

    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.15):
            await work(jobs)

    # Each at its own pace: the slow job ran at start, and far less often.
    assert runs["slow"] >= 1
    assert runs["fast"] > 2 * runs["slow"]
    assert runs["broken"] > 2 * runs["slow"]  # retried at each turn
    assert "error: job broken failed:" in capsys.readouterr().err
