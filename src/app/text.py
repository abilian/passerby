"""How figures and moments read in the app's sentences: in its pages, and
in the text the areas write for them (what needs a look, the instance's
health)."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

# For a missing value.
DASH = "\u2013"


def num(value: float) -> str:
    """12,345 below 100k, then 123k, 1.2M (999,600 too: not 1000k)."""
    if value >= 100_000 and (thousands := round(value / 1000)) < 1000:
        return f"{thousands}k"
    if value >= 100_000:
        return f"{value / 1_000_000:.1f}M"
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


def lasted(span: timedelta) -> str:
    """How long something lasted, to the minute: 12 min, 3 h 05 min, 2 d 4 h."""
    minutes = max(1, round(span.total_seconds() / 60))
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    if days:
        return f"{days} d {hours} h"
    return f"{hours} h {minutes:02d} min" if hours else f"{minutes} min"


def duration(seconds: float | None) -> str:
    """A visit's length: 3m 05s, or 42s; a dash when there is nothing to
    average."""
    if seconds is None:
        return DASH
    minutes, secs = divmod(round(seconds), 60)
    return f"{minutes}m {secs:02d}s" if minutes else f"{secs}s"
