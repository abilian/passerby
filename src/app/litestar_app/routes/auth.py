"""Authentication routes for Litestar application."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated
from zoneinfo import available_timezones

from dishka.integrations.litestar import FromDishka, inject
from litestar import Controller, Response, get, post
from litestar.enums import RequestEncodingType
from litestar.exceptions import ClientException
from litestar.params import Body
from litestar.response import Redirect, Template

from app.litestar_app.auth.guards import auth_guard
from app.litestar_app.auth.session import SessionManager  # noqa: TC001
from app.litestar_app.forms import PASSWORD_ATTEMPTS
from app.litestar_app.repositories import AsyncUserRepository  # noqa: TC001
from app.models.auth import User, check_password_of_no_account, normalize_email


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
        data: Annotated[LoginRequest, Body(media_type=RequestEncodingType.URL_ENCODED)],
        user_repo: FromDishka[AsyncUserRepository],
        session_manager: FromDishka[SessionManager],
    ) -> Response:
        """Handle login form submission."""
        # Find user by email
        user = await user_repo.get_one_or_none(email=normalize_email(data.email))

        password_ok = (
            user.check_password(data.password)
            if user
            else check_password_of_no_account(data.password)
        )
        if user is None or not password_ok:
            return self._login_error("Invalid email or password")

        # Check if user is active
        if not user.is_active:
            return self._login_error("Account is not active")

        # Upgrade hashes left over from the old scheme, now that we hold the
        # plaintext. The request-scoped session commits this on the way out.
        if user.needs_password_rehash:
            user.set_password(data.password)

        response = Redirect(path="/dashboard/")
        session_manager.sign_in(response, user.id)
        return response

    @post("/logout")
    @inject
    async def logout(
        self,
        session_manager: FromDishka[SessionManager],
    ) -> Response:
        """Handle logout."""
        # Redirect to home after logout
        response = Redirect(path="/")
        # Delete session cookie (must specify same path used when setting)
        response.delete_cookie(key=session_manager.cookie_name, path="/")
        return response

    @post("/timezone", guards=[auth_guard], status_code=204)
    @inject
    async def set_timezone(
        self,
        user: FromDishka[User],
        data: TimezoneUpdate,
    ) -> None:
        """Remember the browser's timezone (sent by app.js)."""
        if data.timezone not in available_timezones():
            raise ClientException(detail="Unknown timezone", status_code=400)
        user.timezone = data.timezone
