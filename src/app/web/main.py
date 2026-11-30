"""Litestar application factory."""

from __future__ import annotations

import logging
import time
import traceback
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from dishka import Provider, make_async_container
from dishka.integrations.litestar import setup_dishka
from litestar import Litestar, Request, Response, Router
from litestar.datastructures import CacheControlHeader
from litestar.exceptions import (
    HTTPException,
    NotAuthorizedException,
    PermissionDeniedException,
)
from litestar.openapi import OpenAPIConfig
from litestar.openapi.plugins import SwaggerRenderPlugin
from litestar.plugins.jinja import JinjaTemplateEngine
from litestar.response import Redirect, Template
from litestar.static_files import create_static_files_router
from litestar.status_codes import HTTP_400_BAD_REQUEST, HTTP_500_INTERNAL_SERVER_ERROR
from litestar.template import TemplateConfig
from neozen.core.authz import PermissionDenied
from pagebar import PagebarMiddleware, pagebar_html
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings, get_settings
from app.db import load_models

from .auth import AuthMiddleware
from .di import get_providers
from .forms import INVITATIONS, PASSWORD_ATTEMPTS, remember_range
from .routes import ROUTE_HANDLERS
from .routes.attention import COUNT_STORE
from .routes.tracker import HIT_RATE_LIMIT
from .security import CrossSiteMiddleware, add_security_headers
from .stores import DatabaseStore, SweptMemoryStore
from .transactions import RequestScopeMiddleware, commit_on_success
from .ui import GLOBALS as UI_GLOBALS, STATIC_DIR, STATIC_URL

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Sequence

    from litestar.types import (
        ASGIApp,
        ExceptionHandlersMap,
        Message,
        Receive,
        Scope,
        Send,
    )

log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: Litestar) -> AsyncGenerator[None]:
    """Closes the Dishka container on shutdown, and with it the database
    pool and the icon fetcher's HTTP client."""
    yield
    await app.state.dishka_container.close()


def _is_browser_request(request: Request) -> bool:
    """Check if the request is from a browser (expects HTML)."""
    accept = request.headers.get("accept", "")
    # Browser requests typically have text/html in Accept header
    # API requests use application/json
    return "text/html" in accept and "application/json" not in accept


def unauthorized_handler(request: Request, exc: NotAuthorizedException) -> Response:
    """Handler for 401 Unauthorized errors.

    For browser requests, redirect to login page.
    For API requests, return 401 JSON response.
    """
    if _is_browser_request(request):
        return Redirect(path="/auth/login")
    return Response(
        content={"detail": exc.detail, "status_code": exc.status_code},
        status_code=exc.status_code,
        headers={"WWW-Authenticate": "Bearer"},
    )


# What a person reads for an error, by status. A 400's own detail (a form's
# problem) is shown as it is.
ERROR_PAGES = {
    403: ("Not allowed", "Your account can't open this page."),
    404: ("Not found", "Nothing here: the link may be old, or what it led to deleted."),
    405: ("Not here", "This address doesn't take that kind of request."),
    429: ("Too many attempts", "Wait a minute, then try again."),
    500: (
        "Something went wrong",
        "On our side, not yours. It is logged; trying again may work.",
    ),
}


def error_page(status: int, detail: str = "", traceback_text: str = "") -> Template:
    """An error as a page, for browsers."""
    title, message = ERROR_PAGES.get(status, ("Can't do that", detail))
    return Template(
        "error.html",
        context={
            "status": status,
            "title": title,
            "message": detail if status == HTTP_400_BAD_REQUEST and detail else message,
            "traceback": traceback_text,
        },
        status_code=status,
    )


def http_exception_handler(request: Request, exc: HTTPException) -> Response:
    """Handler for HTTP exceptions (4xx errors).

    These are expected errors (not found, unauthorized, etc.) and should
    not be logged with tracebacks. Browsers get a page, the API JSON.
    """
    if _is_browser_request(request):
        return error_page(exc.status_code, exc.detail)
    content: dict[str, Any] = {"detail": exc.detail, "status_code": exc.status_code}
    if exc.extra:  # which parameter was refused, for a ValidationException
        content["extra"] = exc.extra
    return Response(content=content, status_code=exc.status_code)


def denied_handler(request: Request, _: PermissionDenied) -> Response:
    """What NeoZen refuses, as what we refuse."""
    return http_exception_handler(
        request, PermissionDeniedException(detail="Your role doesn't allow this")
    )


def server_error_handler(request: Request, exc: Exception) -> Response:
    """Handler for unexpected server errors (500 errors).

    These are unexpected errors and should be logged with full tracebacks.
    """
    # The route, not the address: some carry a secret (a share link's
    # token, an invitation's, the identity provider's code).
    route = request.scope.get("path_template", "?")
    log.error("Unhandled exception on %s %s", request.method, route, exc_info=exc)

    debug = request.app.state.settings.debug
    details = "".join(traceback.format_exception(exc)) if debug else ""
    if _is_browser_request(request):
        return error_page(HTTP_500_INTERNAL_SERVER_ERROR, traceback_text=details)
    # The shape of every other error, with the exception itself in debug.
    content: dict[str, Any] = {
        "detail": "Internal server error",
        "status_code": HTTP_500_INTERNAL_SERVER_ERROR,
    }
    if debug:
        content |= {"error": str(exc), "type": type(exc).__name__, "traceback": details}
    return Response(content=content, status_code=HTTP_500_INTERNAL_SERVER_ERROR)


def _pagebar_wanted(scope: Scope, *, debug: bool) -> bool:
    """Pages only, not the tracker, the API or static files; in production,
    for administrators only."""
    path = scope["path"]
    static = {"/t", "/t.js", "/t.gif", "/health", "/favicon.png", "/favicon.ico"}
    if path in static or path.startswith(("/api/", "/docs", "/static/")):
        return False
    user = scope.get("user")
    return debug or (user is not None and user.is_superuser)


def access_log(app: ASGIApp) -> ASGIApp:
    """In development, a line per request: method, path, status and time.
    No address and no query string, and not the static files. Never in
    production: there, the lines would be the visitors' hits, which the app
    keeps no record of (and the server's proxy logs requests already)."""

    async def logged(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"].startswith(f"{STATIC_URL}/"):
            await app(scope, receive, send)
            return
        method = scope.get("method", "")  # every HTTP scope has one
        start = time.perf_counter()
        status = HTTP_500_INTERNAL_SERVER_ERROR  # unless a response starts

        async def sending(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await app(scope, receive, sending)
        finally:
            ms = (time.perf_counter() - start) * 1000
            log.info("%s %s %s %.0f ms", method, scope["path"], status, ms)

    return logged


def pagebar_middleware(*, debug: bool) -> type:
    """The Pagebar performance footer: timings, and the SQL queries with
    their parameters (`unsafe`): those of the page it is on, which whoever
    sees it can read anyway (see _pagebar_wanted)."""
    return PagebarMiddleware.bound(
        package="abilian-analytics",
        unsafe=True,
        enabled=lambda scope: _pagebar_wanted(scope, debug=debug),
    )


def configure_jinja(engine: JinjaTemplateEngine) -> None:
    """The template helpers (ui.py), and ADS's whitespace conventions
    (block tags on lines of their own)."""
    env = engine.engine
    globals_: dict[str, Any] = env.globals  # typed loosely by Jinja
    globals_.update(UI_GLOBALS, pagebar_html=pagebar_html)
    env.trim_blocks = True
    env.lstrip_blocks = True


def template_config() -> TemplateConfig:
    """The pages' templates, configured. Shared with the tests' app."""
    # ken: TemplateConfig is declared as TemplateConfig[EngineType] over an
    # unbound TypeVar, so no concrete engine satisfies it. Upstream typing
    # defect; each checker needs telling separately.
    return TemplateConfig(  # pyrefly: ignore[bad-specialization]
        directory=Path(__file__).parent / "templates",
        engine=JinjaTemplateEngine,
        engine_callback=configure_jinja,
    )


def static_files_router() -> Router:
    """The stylesheet, scripts, fonts and images, at /static/.

    Pages link stylesheets and scripts with a hash of their content
    (`ui.asset`), so a change reaches browsers at once; what the CSS refers
    to (fonts, icons) isn't, so everything is cached for a day rather than
    for good. Litestar sets ETags: revalidating after that is cheap."""
    return create_static_files_router(
        path=STATIC_URL,
        directories=[STATIC_DIR],
        cache_control=CacheControlHeader(max_age=86400, public=True),
        include_in_schema=False,
    )


def create_app(
    settings: Settings | None = None, providers: Sequence[Provider] | None = None
) -> Litestar:
    """Create and configure the Litestar application: from the environment's
    settings and the providers of di.py, unless given others (the tests)."""
    settings = settings or get_settings()
    load_models()

    # OpenAPI configuration
    openapi_config = OpenAPIConfig(
        title="Abilian Analytics API",
        version="1.0.0",
        description=(
            "Privacy-focused, self-hosted web analytics API. "
            "Authenticate using Bearer token in the Authorization header."
        ),
        path="/docs",
        render_plugins=[SwaggerRenderPlugin()],
    )

    # 4xx are expected and logged without tracebacks; 5xx are not.
    exception_handlers: ExceptionHandlersMap = {
        NotAuthorizedException: unauthorized_handler,  # browsers go to the login
        HTTPException: http_exception_handler,
        PermissionDenied: denied_handler,
        Exception: server_error_handler,
    }

    # Create Litestar app
    # Note: debug=False to prevent Litestar from logging tracebacks for all exceptions.
    # We handle logging ourselves: 4xx errors are silent, 5xx errors log tracebacks.
    app = Litestar(
        openapi_config=openapi_config,
        route_handlers=[*ROUTE_HANDLERS, static_files_router()],
        before_send=[add_security_headers, remember_range],
        debug=False,
        # Logging is the process's to set up (Myxo's format), not Litestar's.
        logging_config=None,
        lifespan=[lifespan],
        middleware=[
            CrossSiteMiddleware,
            RequestScopeMiddleware,
            AuthMiddleware,
            pagebar_middleware(debug=settings.debug),
        ],
        template_config=template_config(),
        exception_handlers=exception_handlers,
        # The only after_request hook: a closer layer's would replace it (tested).
        after_request=commit_on_success,
    )

    app.state.settings = settings  # for the error handlers, and the templates
    # Set up Dishka dependency injection
    container = make_async_container(
        *(providers or get_providers()), context={Settings: settings}
    )
    setup_dishka(container, app)
    # The password and invitation limits count in the database, for every
    # worker to see. The tracker's limit and the bell's count, read by each
    # hit and each page, in memory: the database store would take a
    # connection of its own each time, and Litestar's limiter holds a lock
    # around its two transactions, which would queue every hit behind them.
    for name in (PASSWORD_ATTEMPTS.store, INVITATIONS.store):
        app.stores.register(
            name,
            DatabaseStore(
                lambda: container.get(async_sessionmaker[AsyncSession]), name
            ),
        )
    for name in (HIT_RATE_LIMIT.store, COUNT_STORE):
        app.stores.register(name, SweptMemoryStore())

    return app
