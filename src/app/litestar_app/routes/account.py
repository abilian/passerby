"""The signed-in user's own account: password and API token."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any

from dishka.integrations.litestar import FromDishka, inject
from litestar import Controller, get, post
from litestar.params import FromQuery  # noqa: TC002 - Litestar reads it at runtime
from litestar.response import Redirect, Template

from app.litestar_app.auth.guards import auth_guard
from app.litestar_app.auth.session import SessionManager  # noqa: TC001 - Dishka
from app.litestar_app.forms import PASSWORD_ATTEMPTS, FormBody
from app.litestar_app.ui import Sidebar  # noqa: TC001 - Dishka
from app.models.auth import User  # noqa: TC001 - Dishka

MIN_PASSWORD_LENGTH = 10
TOKEN_DAYS = 365

# Messages after a redirect, named in the query string (never the token).
NOTICES = {
    "password": "Your password is changed; other devices are signed out.",
    "sessions": "Every other device is signed out.",
    "revoked": "The API token is revoked: it no longer opens the API.",
}


@dataclass
class PasswordForm:
    current: str
    new: str
    again: str


def password_problem(user: User, form: PasswordForm) -> str | None:
    """Why a password change is refused, or None."""
    if not user.check_password(form.current):
        return "The current password is wrong."
    if len(form.new) < MIN_PASSWORD_LENGTH:
        return f"The new password needs {MIN_PASSWORD_LENGTH} characters at least."
    if form.new != form.again:
        return "The two new passwords differ."
    return None


class AccountController(Controller):
    path = "/account"
    guards = [auth_guard]  # noqa: RUF012
    include_in_schema = False  # pages, not the API: /docs is the API's

    @staticmethod
    def page(user: User, sidebar: Sidebar, **context: Any) -> Template:
        status = 400 if context.get("error") else 200
        return Template(
            "account.html",
            context={"user": user, "sidebar": sidebar, **context},
            status_code=status,
        )

    @get("/")
    @inject
    async def account(
        self,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        done: FromQuery[str] = "",
    ) -> Template:
        """The account page; `done` names what was just changed."""
        return self.page(user, sidebar, notice=NOTICES.get(done, ""))

    @post("/password", middleware=[PASSWORD_ATTEMPTS.middleware])
    @inject
    async def change_password(
        self,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        session_manager: FromDishka[SessionManager],
        data: Annotated[PasswordForm, FormBody],
    ) -> Redirect | Template:
        """Change one's password, knowing the current one. Rate-limited like
        the login: it checks a password."""
        if problem := password_problem(user, data):
            return self.page(user, sidebar, error=problem)
        user.set_password(data.new)
        # Whoever else held a session (a stolen cookie, a forgotten
        # computer) is out; this device stays in with a fresh one.
        return self.everyone_out_but_here(user, session_manager, "password")

    @post("/sessions/end")
    @inject
    async def end_sessions(
        self,
        user: FromDishka[User],
        session_manager: FromDishka[SessionManager],
    ) -> Redirect:
        """Sign out every other device."""
        return self.everyone_out_but_here(user, session_manager, "sessions")

    @staticmethod
    def everyone_out_but_here(
        user: User, session_manager: SessionManager, done: str
    ) -> Redirect:
        user.end_sessions()
        response = Redirect(path="/account/", query_params={"done": done})
        session_manager.sign_in(response, user.id)
        return response

    @post("/token")
    @inject
    async def issue_token(
        self,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
    ) -> Template:
        """A new API token, replacing any other. Shown once, on this answer:
        never in a URL, and only its hash is stored."""
        token = user.generate_api_token(expires_in_days=TOKEN_DAYS)
        return self.page(user, sidebar, token=token)

    @post("/token/revoke")
    @inject
    async def revoke_token(
        self,
        user: FromDishka[User],
    ) -> Redirect:
        user.revoke_api_token()
        return Redirect(path="/account/", query_params={"done": "revoked"})
