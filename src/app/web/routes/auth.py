"""Authentication routes for Litestar application."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated
from zoneinfo import available_timezones

from dishka.integrations.litestar import FromDishka, inject
from litestar import Controller, Request, Response, get, post
from litestar.enums import RequestEncodingType
from litestar.exceptions import ClientException
from litestar.params import Body, JSONBody
from litestar.response import Redirect, Template
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: TC002 - Dishka

from app.accounts.models import User  # noqa: TC001 - Dishka
from app.accounts.users import authenticate
from app.web.auth.guards import auth_guard
from app.web.auth.session import SessionManager  # noqa: TC001
from app.web.forms import PASSWORD_ATTEMPTS


@dataclass
class LoginRequest:
    """Login request data."""

    email: str
    password: str


@dataclass
class TimezoneUpdate:
    timezone: str


class AuthController(Controller):
    """Authentication routes controller."""

    path = "/auth"
    include_in_schema = False  # pages, not the API: /docs is the API's

    @get("/login")
    async def login_form(self) -> Template:
        """Render login form."""
        return Template(template_name="auth/login.html")

    def _login_error(self, message: str) -> Template:
        """Render login form with error message."""
        return Template(
            template_name="auth/login.html",
            context={"error": message},
            status_code=401,
        )

    @post("/login", middleware=[PASSWORD_ATTEMPTS.middleware])
    @inject
    async def login(
        self,
        request: Request,
        data: Annotated[LoginRequest, Body(media_type=RequestEncodingType.URL_ENCODED)],
        db: FromDishka[AsyncSession],
        session_manager: FromDishka[SessionManager],
    ) -> Response:
        """Handle login form submission. A deactivated account gets the same
        answer as a wrong password: it tells nobody the account exists."""
        user = await authenticate(db, data.email, data.password)
        if user is None:
            return self._login_error("Invalid email or password")
        response = Redirect(path="/dashboard/")
        await session_manager.sign_in(request, response, user)
        return response

    @post("/logout")
    @inject
    async def logout(
        self,
        request: Request,
        session_manager: FromDishka[SessionManager],
    ) -> Response:
        """Sign out: the session ends, and its cookie goes."""
        response = Redirect(path="/")
        await session_manager.sign_out(request, response)
        return response

    @post("/timezone", guards=[auth_guard], status_code=204)
    @inject
    async def set_timezone(
        self,
        user: FromDishka[User],
        data: JSONBody[TimezoneUpdate],
    ) -> None:
        """Remember the browser's timezone (sent by app.js)."""
        if data.timezone not in available_timezones():
            raise ClientException(detail="Unknown timezone", status_code=400)
        user.timezone = data.timezone
