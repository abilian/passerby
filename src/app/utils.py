from __future__ import annotations

from datetime import UTC, datetime


def utcnow() -> datetime:
    """Get the current UTC time."""
    return datetime.now(UTC)


__all__ = ["utcnow"]
