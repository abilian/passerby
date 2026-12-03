"""Dishka dependency injection providers for Litestar app."""

from __future__ import annotations

from collections.abc import (  # noqa: TC003 - Dishka needs this at runtime
    AsyncIterator,
)
from typing import TYPE_CHECKING

import httpx
from dishka import Provider, Scope, from_context, provide
from dishka.integrations.litestar import LitestarProvider
from litestar import Request  # noqa: TC002 - Dishka resolves this at runtime
from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from passerby.accounts.models import User  # noqa: TC001 - Dishka resolves this at runtime
from passerby.accounts.oidc import Identities, IdentityProvider
from passerby.accounts.roles import Permission
from passerby.accounts.sessions import Sessions
from passerby.alerts.send import Sender, WebhookClient, webhook_client
from passerby.config import Settings
from passerby.db import utcnow
from passerby.organizations.access import Access
from passerby.organizations.members import Members
from passerby.projects.icons import IconFetcher, icon_client
from passerby.projects.models import Project, ProjectLabel, ProjectStar
from passerby.reporting.stats import AsyncStatsService
from passerby.tracking.geoip import GeoIP

from .auth.guards import get_project, require_user
from .auth.session import SessionManager
from .repositories import (
    AsyncEventRepository,
    AsyncProjectRepository,
    AsyncUnclaimedHostRepository,
    AsyncUserRepository,
    AsyncVisitRepository,
)
from .routes.attention import bell_count
from .ui import Sidebar

if TYPE_CHECKING:
    from uuid import UUID


# What the identity provider gets to answer, in seconds: someone is waiting.
OIDC_TIMEOUT = 10


class CoreProvider(Provider):
    """Core application dependencies (APP scope)."""

    scope = Scope.APP

    # The app's settings, as create_app was given them (the container's
    # context): one object for the providers and the error handlers.
    settings = from_context(provides=Settings, scope=Scope.APP)

    @provide
    async def async_engine(self, settings: Settings) -> AsyncIterator[AsyncEngine]:
        """Provide async SQLAlchemy engine."""
        engine = create_async_engine(
            settings.async_database_url,
            echo=False,  # Disable SQL query logging
        )
        yield engine
        await engine.dispose()

    @provide
    def session_factory(self, engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
        """Provide async session factory."""
        return async_sessionmaker(
            engine,
            expire_on_commit=False,
        )

    @provide
    def geoip(self, settings: Settings) -> GeoIP:
        """Provide GeoIP service."""
        return GeoIP(settings)

    @provide
    async def icon_fetcher(self) -> AsyncIterator[IconFetcher]:
        """The favicon fetcher, and the HTTP client it keeps open."""
        async with icon_client() as client:
            yield IconFetcher(client)

    @provide
    async def webhooks(self) -> AsyncIterator[WebhookClient]:
        """The client alerts are posted with, from the settings' tests."""
        async with webhook_client() as client:
            yield client

    @provide
    async def identity_provider(
        self, settings: Settings
    ) -> AsyncIterator[IdentityProvider]:
        """The identity provider, and the HTTP client it is asked with."""
        async with httpx.AsyncClient(timeout=OIDC_TIMEOUT) as client:
            yield IdentityProvider(settings, client)


class DatabaseProvider(Provider):
    """Database session provider (REQUEST scope)."""

    scope = Scope.REQUEST

    @provide
    async def session(
        self,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> AsyncIterator[AsyncSession]:
        """The request's session. A successful request commits it
        (transactions.commit_on_success); closing it rolls back the rest."""
        async with session_factory() as session:
            yield session


class RepositoryProvider(Provider):
    """Repository providers (REQUEST scope)."""

    scope = Scope.REQUEST

    @provide
    def sessions(self, session: AsyncSession, settings: Settings) -> Sessions:
        """Accounts' sign-in sessions, in the request's database session."""
        return Sessions(session, settings)

    @provide
    def identities(
        self, session: AsyncSession, settings: Settings, provider: IdentityProvider
    ) -> Identities:
        """The accounts' identities, in the request's database session."""
        return Identities(session, settings, provider)

    @provide
    def access(self, session: AsyncSession) -> Access:
        """What accounts may do, as the request's database session has it."""
        return Access(session)

    @provide
    def members(self, session: AsyncSession, settings: Settings) -> Members:
        """Organizations' members, in the request's database session."""
        return Members(session, settings)

    @provide
    def session_manager(self, settings: Settings, sessions: Sessions) -> SessionManager:
        """The session cookie."""
        return SessionManager(settings, sessions)

    @provide
    def user_repository(self, session: AsyncSession) -> AsyncUserRepository:
        """Provide UserRepository."""
        return AsyncUserRepository(session=session)

    @provide
    def project_repository(self, session: AsyncSession) -> AsyncProjectRepository:
        return AsyncProjectRepository(session=session)

    @provide
    def visit_repository(self, session: AsyncSession) -> AsyncVisitRepository:
        return AsyncVisitRepository(session=session)

    @provide
    def event_repository(self, session: AsyncSession) -> AsyncEventRepository:
        return AsyncEventRepository(session=session)

    @provide
    def unclaimed_host_repository(
        self, session: AsyncSession
    ) -> AsyncUnclaimedHostRepository:
        return AsyncUnclaimedHostRepository(session=session)


class RequestContextProvider(Provider):
    """Per-request context drawn from the connection.

    Both authentication paths (session cookie and bearer token) put the
    user on the connection scope, so handlers inject the user and the
    service they address instead of re-deriving them. These factories are
    lazy: a handler that does not ask for them never runs them.
    """

    scope = Scope.REQUEST

    @provide
    def current_user(self, request: Request) -> User:
        """Provide the authenticated user for the current request."""
        return require_user(request)

    @provide
    async def project(self, request: Request, access: Access, user: User) -> Project:
        """Provide the path's project, once the user is known to set it up."""
        project_id = request.path_params["project_id"]
        return await get_project(access, project_id, user, Permission.UPDATE)

    @provide
    async def sidebar(
        self,
        request: Request,
        user: User,
        access: Access,
        members: Members,
        db: AsyncSession,
        stats: AsyncStatsService,
    ) -> Sidebar:
        """What the frame shows: the projects the user sets up, then those
        they only read, starred ones first, then by name whatever its case
        (the database would put "Zeta" before "alpha"), and the bell's count."""
        latest_stars = list(
            await db.scalars(
                select(ProjectStar.project_id)
                .where(ProjectStar.user_id == user.id)
                .order_by(ProjectStar.created_at.desc())
            )
        )
        stars = set(latest_stars)
        readable = sorted(
            await db.scalars(
                select(Project).where(await access.projects(user, Permission.READ))
            ),
            key=lambda p: (p.id not in stars, p.name.casefold()),
        )
        theirs = [p for p in readable if await access.may(user, Permission.UPDATE, p)]
        active = [p for p in theirs if p.is_active]
        # A way of sorting the projects one sets up: no label of the others.
        labels: dict[UUID, list[str]] = {}
        for project_id, name in await db.execute(
            select(ProjectLabel.project_id, ProjectLabel.name).where(
                ProjectLabel.project_id.in_([p.id for p in theirs])
            )
        ):
            labels.setdefault(project_id, []).append(name)
        return Sidebar(
            active,
            is_staff=user.is_staff,
            archived=[p for p in theirs if not p.is_active],
            is_superuser=user.is_superuser,
            shared=[p for p in readable if p.is_active and p not in theirs],
            attention=await bell_count(request, stats, user, active),
            stars=latest_stars,
            labels=labels,
            organizations=await members.organizations_of(user),
        )


class ServiceProvider(Provider):
    """Application service providers (REQUEST scope)."""

    scope = Scope.REQUEST

    @provide
    def stats_service(self, session: AsyncSession) -> AsyncStatsService:
        return AsyncStatsService(session, utcnow())

    @provide
    def sender(self, client: WebhookClient, settings: Settings) -> Sender:
        return Sender(client, settings, utcnow())


def get_providers() -> list[Provider]:
    """Get all Dishka providers for the application.

    LitestarProvider supplies the framework's own request-scoped objects
    (Request, WebSocket), which providers need in order to read the
    connection.
    """
    return [
        CoreProvider(),
        DatabaseProvider(),
        RepositoryProvider(),
        RequestContextProvider(),
        ServiceProvider(),
        LitestarProvider(),
    ]
