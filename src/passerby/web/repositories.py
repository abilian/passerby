"""Async repositories for the Litestar application."""

from __future__ import annotations

from advanced_alchemy.filters import OrderBy
from advanced_alchemy.repository import SQLAlchemyAsyncRepository

from passerby.accounts.models import User
from passerby.projects.models import Project, UnclaimedHost
from passerby.tracking.models import Event, Visit

# Lists of visits and events, the latest first. The id breaks ties: rows
# at the same instant still come in one order, so pages of a list never
# repeat or skip one.
NEWEST_VISITS_FIRST = (
    OrderBy(field_name="started_at", sort_order="desc"),
    OrderBy(field_name="id", sort_order="desc"),
)
NEWEST_EVENTS_FIRST = (
    OrderBy(field_name="occurred_at", sort_order="desc"),
    OrderBy(field_name="id", sort_order="desc"),
)


class AsyncUserRepository(SQLAlchemyAsyncRepository[User]):
    model_type = User


class AsyncProjectRepository(SQLAlchemyAsyncRepository[Project]):
    model_type = Project


class AsyncVisitRepository(SQLAlchemyAsyncRepository[Visit]):
    model_type = Visit
    # A page of visits and their total: two queries, not one with
    # COUNT(*) OVER (), which makes SQLite read every row of the project
    # (0.4 s for 110k visits, against 3 ms for a plain count).
    count_with_window_function = False


class AsyncEventRepository(SQLAlchemyAsyncRepository[Event]):
    model_type = Event
    count_with_window_function = False  # as for visits


class AsyncUnclaimedHostRepository(SQLAlchemyAsyncRepository[UnclaimedHost]):
    model_type = UnclaimedHost
