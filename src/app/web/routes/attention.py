"""What needs attention: the bell in the top bar, and its page."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Annotated

from dishka.integrations.litestar import FromDishka, inject
from litestar import Controller, Request, get, post
from litestar.response import Redirect, Template
from sqlalchemy import delete, or_
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: TC002 - Dishka

from app.accounts.models import User  # noqa: TC001 - Dishka
from app.db import utcnow
from app.reporting.attention import DISMISS_FOR, find_attention
from app.reporting.models import Dismissal
from app.reporting.stats import AsyncStatsService  # noqa: TC001 - Dishka
from app.web.auth.guards import auth_guard
from app.web.forms import FormBody
from app.web.ui import Sidebar  # noqa: TC001 - Dishka

if TYPE_CHECKING:
    from collections.abc import Sequence

    from app.projects.models import Project

# The bell's count, kept this long per user: every page shows it, and finding
# the problems reads the overview's figures (a quarter of a second for a few
# dozen projects). A dismissal clears it; a new problem waits this long.
COUNT_STORE = "attention"
COUNT_FOR = timedelta(minutes=5)
# At most this many problems dismissed at once: one form's worth.
MAX_DISMISSED = 500


async def bell_count(
    request: Request,
    stats: AsyncStatsService,
    user: User,
    owned: Sequence[Project],
) -> int:
    """How many things need the user's look, as the bell shows it."""
    store = request.app.stores.get(COUNT_STORE)
    key = str(user.id)
    if (cached := await store.get(key)) is not None:
        return int(cached)
    attention = await find_attention(stats, user, owned, is_staff=user.is_staff)
    await store.set(key, str(attention.count), expires_in=COUNT_FOR)
    return attention.count


@dataclass
class DismissForm:
    keys: str  # the problems shown, space-separated (Problem.key, unclaimed_key)


class AttentionController(Controller):
    path = "/attention"
    guards = [auth_guard]  # noqa: RUF012
    include_in_schema = False  # pages, not the API: /docs is the API's

    @get("/")
    @inject
    async def attention(
        self,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        stats_service: FromDishka[AsyncStatsService],
    ) -> Template:
        """The problems of the user's projects over the last week, the worst
        first, and for staff, the hostnames no project claims."""
        attention = await find_attention(
            stats_service, user, sidebar.projects, is_staff=sidebar.is_staff
        )
        context = {"user": user, "sidebar": sidebar, "attention": attention}
        return Template("attention.html", context=context)

    @post("/dismiss")
    @inject
    async def dismiss(
        self,
        request: Request,
        user: FromDishka[User],
        db: FromDishka[AsyncSession],
        data: Annotated[DismissForm, FormBody],
    ) -> Redirect:
        """Hide the problems listed for a while (DISMISS_FOR), and count
        again."""
        keys = {key[:300] for key in data.keys.split()[:MAX_DISMISSED]}
        # First: the store has a transaction of its own, which SQLite would
        # keep waiting behind this request's writes.
        # ponytail: a page counted meanwhile caches the old count, for
        # COUNT_FOR at most.
        await request.app.stores.get(COUNT_STORE).delete(str(user.id))
        await db.execute(
            delete(Dismissal).where(
                Dismissal.user_id == user.id,
                or_(
                    Dismissal.key.in_(keys),
                    Dismissal.created_at <= utcnow() - DISMISS_FOR,
                ),
            )
        )
        db.add_all(Dismissal(user_id=user.id, key=key) for key in keys)
        return Redirect(path="/attention/")
