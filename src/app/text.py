"""How figures and moments read in the app's sentences: in its pages, and
in the text the areas write for them (what needs a look, the instance's
health)."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo


def num(value: float) -> str:
    """12,345 below 100k, then 123k, 1.2M."""
    if value >= 1_000_000:
        return f"{value / 1_000_000:.1f}M"
    if value >= 100_000:
        return f"{value / 1000:.0f}k"
    return f"{value:,.0f}"


def when(moment: datetime, tz: str, now: datetime | None = None) -> str:
    """A moment in the viewer's timezone: 11 Nov 10:02, with the year when
    it isn't this year's."""
    local = moment.astimezone(ZoneInfo(tz))
    this_year = (now or datetime.now(tz=local.tzinfo)).astimezone(local.tzinfo).year
    day = f"{local.day} {local:%b}" + (
        "" if local.year == this_year else f" {local.year}"
    )
    return f"{day} {local:%H:%M}"
