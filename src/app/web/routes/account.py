"""The signed-in user's own account: password, API token, email reports."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any
from zoneinfo import ZoneInfo

from dishka.integrations.litestar import FromDishka, inject
from litestar import Controller, Request, get, post
from litestar.params import FromQuery  # noqa: TC002 - Litestar reads it at runtime
from litestar.response import Redirect, Template
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: TC002 - Dishka

from app.accounts.models import User  # noqa: TC001 - Dishka
from app.accounts.sessions import Sessions  # noqa: TC001 - Dishka
from app.alerts.models import Frequency, ReportSubscription
from app.db import utcnow
from app.web.auth.guards import auth_guard
from app.web.auth.session import SessionManager  # noqa: TC001 - Dishka
from app.web.forms import PASSWORD_ATTEMPTS, FormBody
from app.web.ui import Sidebar  # noqa: TC001 - Dishka

MIN_PASSWORD_LENGTH = 10
TOKEN_DAYS = 365

# Messages after a redirect, named in the query string (never the token).
NOTICES = {
    "password": "Your password is changed; other devices are signed out.",
    "sessions": "Every other device is signed out.",
    "revoked": "The API token is revoked: it no longer opens the API.",
    "reports": "Your email reports are saved.",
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
    async def page(
        db: AsyncSession, user: User, sidebar: Sidebar, **context: Any
    ) -> Template:
        status = 400 if context.get("error") else 200
        reports = dict(
            (
                await db.execute(
                    select(
                        ReportSubscription.project_id, ReportSubscription.frequency
                    ).where(ReportSubscription.user_id == user.id)
                )
            )
            .tuples()
            .all()
        )
        return Template(
            "account.html",
            context={"user": user, "sidebar": sidebar, "reports": reports, **context},
            status_code=status,
        )

    @get("/")
    @inject
    async def account(
        self,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        db: FromDishka[AsyncSession],
        done: FromQuery[str] = "",
    ) -> Template:
        """The account page; `done` names what was just changed."""
        return await self.page(db, user, sidebar, notice=NOTICES.get(done, ""))

    @post("/password", middleware=[PASSWORD_ATTEMPTS.middleware])
    @inject
    async def change_password(
        self,
        request: Request,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        session_manager: FromDishka[SessionManager],
        sessions: FromDishka[Sessions],
        db: FromDishka[AsyncSession],
        data: Annotated[PasswordForm, FormBody],
    ) -> Redirect | Template:
        """Change one's password, knowing the current one. Rate-limited like
        the login: it checks a password."""
        if problem := password_problem(user, data):
            return await self.page(db, user, sidebar, error=problem)
        user.set_password(data.new)
        # Whoever else held a session (a stolen cookie, a forgotten
        # computer) is out; this device stays in with a fresh one.
        return await self.everyone_out_but_here(
            request, user, sessions, session_manager, "password"
        )

    @post("/sessions/end")
    @inject
    async def end_sessions(
        self,
        request: Request,
        user: FromDishka[User],
        sessions: FromDishka[Sessions],
        session_manager: FromDishka[SessionManager],
    ) -> Redirect:
        """Sign out every other device."""
        return await self.everyone_out_but_here(
            request, user, sessions, session_manager, "sessions"
        )

    @staticmethod
    async def everyone_out_but_here(
        request: Request,
        user: User,
        sessions: Sessions,
        session_manager: SessionManager,
        done: str,
    ) -> Redirect:
        await sessions.end_all(user)
        response = Redirect(path="/account/", query_params={"done": done})
        await session_manager.sign_in(request, response, user)
        return response

    @post("/token")
    @inject
    async def issue_token(
        self,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        db: FromDishka[AsyncSession],
    ) -> Template:
        """A new API token, replacing any other. Shown once, on this answer:
        never in a URL, and only its hash is stored."""
        token = user.generate_api_token(expires_in_days=TOKEN_DAYS)
        return await self.page(db, user, sidebar, token=token)

    @post("/reports")
    @inject
    async def set_reports(
        self,
        request: Request,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        db: FromDishka[AsyncSession],
    ) -> Redirect:
        """Which projects the user gets an email report of, and how often:
        a field per project they can read (report-<id>: weekly, monthly, or
        empty for none). A new report's first goes on the next Monday, or
        1st: the day it is asked for counts as sent."""
        form = await request.form()
        today = utcnow().astimezone(ZoneInfo(user.timezone)).date()
        current = {
            s.project_id: s
            for s in await db.scalars(
                select(ReportSubscription).where(ReportSubscription.user_id == user.id)
            )
        }
        for project in sidebar.projects + sidebar.shared:
            choice = form.get(f"report-{project.id}", "")
            subscription = current.get(project.id)
            if choice not in set(Frequency):
                if subscription is not None:
                    await db.delete(subscription)
            elif subscription is not None:
                subscription.frequency = Frequency(choice)
            else:
                db.add(
                    ReportSubscription(
                        user_id=user.id,
                        project_id=project.id,
                        frequency=Frequency(choice),
                        last_sent_on=today,
                    )
                )
        return Redirect(path="/account/", query_params={"done": "reports"})

    @post("/token/revoke")
    @inject
    async def revoke_token(
        self,
        user: FromDishka[User],
    ) -> Redirect:
        user.revoke_api_token()
        return Redirect(path="/account/", query_params={"done": "revoked"})
