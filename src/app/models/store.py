"""The app's key-value store, as stored."""

from __future__ import annotations

from datetime import datetime

from advanced_alchemy.base import UUIDAuditBase
from sqlalchemy import LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column

# A store's namespace and a client's address, with Litestar's prefix.
MAX_STORE_KEY = 255


class StoreEntry(UUIDAuditBase):
    """A value of the app's key-value store (`litestar_app.stores`): the
    rate limits' counts, which every worker must see. Expired entries are
    deleted by the daily purge."""

    key: Mapped[str] = mapped_column(String(MAX_STORE_KEY), unique=True)
    value: Mapped[bytes] = mapped_column(LargeBinary)
    expires_at: Mapped[datetime | None] = mapped_column(default=None, index=True)
