"""Public pages."""

from __future__ import annotations

from dishka.integrations.litestar import FromDishka, inject
from litestar import Controller, Request, Response, get
from litestar.exceptions import NotFoundException
from litestar.response import Redirect, Template

from app.litestar_app.config import Settings  # noqa: TC001 - Dishka
from app.litestar_app.static_files import StaticFile

FAVICON = StaticFile.load("favicon.png", "image/png", max_age=7 * 86400)


class HomeController(Controller):
    path = ""
    include_in_schema = False  # pages, not the API: /docs is the API's

    @get("/")
    @inject
    async def index(
        self, request: Request, settings: FromDishka[Settings]
    ) -> Template | Redirect:
        """The way in; signed in, straight to the overview."""
        if request.scope.get("user"):
            return Redirect(path="/dashboard/")
        return Template(template_name="home.html", context={"demo": settings.debug})

    @get("/demo/")
    @inject
    async def demo(self, request: Request, settings: FromDishka[Settings]) -> Template:
        """A page carrying the tracker, to try it in development. Its hits
        count if a project claims this server's hostname."""
        if not settings.debug:
            raise NotFoundException
        return Template(
            template_name="demo.html",
            context={"user": request.scope.get("user"), "host": request.url.hostname},
        )

    @get(["/favicon.png", "/favicon.ico"])
    async def favicon(self, request: Request) -> Response[bytes]:
        """A PNG. Pages link to /favicon.png; browsers still ask for
        /favicon.ico by default on pages that don't (JSON, /docs)."""
        return FAVICON.response(request)

    @get("/health")
    async def health(self) -> dict[str, str]:
        return {"status": "ok"}
