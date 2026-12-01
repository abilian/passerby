"""Authentication routes for Litestar application."""

from __future__ import annotations

from dataclasses import dataclass
from hmac import compare_digest
from typing import Annotated
from zoneinfo import available_timezones

from dishka.integrations.litestar import FromDishka, inject
from litestar import Controller, Request, Response, get, post
from litestar.enums import RequestEncodingType
from litestar.exceptions import ClientException, NotFoundException
from litestar.params import (
    Body,
    FromPath,
    FromQuery,
    JSONBody,
    QueryParameter,
)
from litestar.response import Redirect, Template
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: TC002 - Dishka

from passerby.accounts.models import User, user_with_email
from passerby.accounts.oidc import CALLBACK_PATH, Identities, SignInRefusedError
from passerby.accounts.users import authenticate
from passerby.config import Settings  # noqa: TC001 - Dishka
from passerby.demo.traffic import OWNER_EMAIL, sign_in_token
from passerby.web.auth.guards import auth_guard, get_current_user
from passerby.web.auth.identity import (
    STATE_COOKIE,
    oidc_guard,
    reason,
    set_state,
    to_provider,
    to_reason,
)
from passerby.web.auth.session import SessionManager  # noqa: TC001
from passerby.web.forms import PASSWORD_ATTEMPTS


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
    async def login_form(
        self, request: Request, refused: FromQuery[str] = ""
    ) -> Template:
        """Render login form; `refused` names why the identity provider's
        sign-in was."""
        return Template(
            template_name="auth/login.html",
            context={"error": reason(request, refused)},
        )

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

    @get("/demo/{token:str}")
    @inject
    async def demo(
        self,
        request: Request,
        token: FromPath[str],
        db: FromDishka[AsyncSession],
        settings: FromDishka[Settings],
        session_manager: FromDishka[SessionManager],
    ) -> Redirect:
        """A demo instance's sign-in link, which it prints at start: its
        owner's account, without a password. Whoever reads the app's log,
        or knows SECRET_KEY, may use it."""
        owner = await db.scalar(user_with_email(OWNER_EMAIL))
        if not (
            settings.demo and owner and compare_digest(token, sign_in_token(settings))
        ):
            raise NotFoundException
        response = Redirect(path="/dashboard/")
        await session_manager.sign_in(request, response, owner)
        return response

    @post("/oidc", guards=[oidc_guard], middleware=[PASSWORD_ATTEMPTS.middleware])
    @inject
    async def oidc(
        self, request: Request, identities: FromDishka[Identities]
    ) -> Redirect:
        """Sign in through the identity provider. Rate-limited, as each
        attempt is kept until it expires."""
        return await to_provider(request, identities)

    @get(CALLBACK_PATH.removeprefix(path), guards=[oidc_guard])
    @inject
    async def oidc_callback(
        self,
        request: Request,
        identities: FromDishka[Identities],
        session_manager: FromDishka[SessionManager],
        code: FromQuery[str] = "",
        oauth_state: Annotated[str, QueryParameter(name="state")] = "",
        error: FromQuery[str] = "",
    ) -> Redirect:
        """Back from the identity provider: signed in, or linked to the
        account that asked for it."""
        try:
            result = await identities.receive(
                code,
                oauth_state,
                browser_state=request.cookies.get(STATE_COOKIE),
                error=error,
            )
            if result.existing_subject_id:
                await identities.link(get_current_user(request), result)
                response = Redirect(path="/account/", query_params={"done": "linked"})
            else:
                user = await identities.account_of(result.user_info)
                response = Redirect(path="/dashboard/")
                await session_manager.sign_in(request, response, user)
        except SignInRefusedError as refused:
            response = to_reason(request, refused)
        set_state(request, response, "")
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
