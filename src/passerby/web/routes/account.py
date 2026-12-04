"""The signed-in user's own account: password, API token, email reports."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any
from zoneinfo import ZoneInfo

from dishka.integrations.litestar import FromDishka, inject
from litestar import Controller, Request, get, post
from litestar.exceptions import ClientException
from litestar.params import FromQuery  # noqa: TC002 - Litestar reads it at runtime
from litestar.response import Redirect, Template
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: TC002 - Dishka

from passerby.accounts.models import User  # noqa: TC001 - Dishka
from passerby.accounts.oidc import Identities  # noqa: TC001 - Dishka
from passerby.accounts.sessions import Sessions  # noqa: TC001 - Dishka
from passerby.accounts.tokens import Tokens
from passerby.alerts.models import Frequency, ReportSubscription
from passerby.db import utcnow
from passerby.web.auth.guards import auth_guard
from passerby.web.auth.identity import oidc_guard, reason, to_provider
from passerby.web.auth.session import SessionManager  # noqa: TC001 - Dishka
from passerby.web.forms import PASSWORD_ATTEMPTS, FormBody
from passerby.web.ui import Sidebar  # noqa: TC001 - Dishka

MIN_PASSWORD_LENGTH = 10
TOKEN_DAYS = 365

# Messages after a redirect, named in the query string (never the token).
NOTICES = {
    "password": "Your password is changed; other devices are signed out.",
    "sessions": "Every other device is signed out.",
    "revoked": "The API token is revoked: it no longer opens the API.",
    "reports": "Your email reports are saved.",
    "linked": "Your identity is linked: it signs you in from now on.",
    "unlinked": "Your identity is unlinked.",
}


@dataclass
class LinkForm:
    current: str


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
        db: AsyncSession,
        user: User,
        sidebar: Sidebar,
        identities: Identities,
        **context: Any,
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
            context={
                "user": user,
                "sidebar": sidebar,
                "reports": reports,
                "identity": await identities.linked(user),
                "api_token": await Tokens(db).current(user),
                **context,
            },
            status_code=status,
        )

    @get("/")
    @inject
    async def account(
        self,
        request: Request,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        identities: FromDishka[Identities],
        db: FromDishka[AsyncSession],
        done: FromQuery[str] = "",
        refused: FromQuery[str] = "",
    ) -> Template:
        """The account page; `done` names what was just changed, `refused`
        why the identity provider's sign-in, or link, was."""
        return await self.page(
            db,
            user,
            sidebar,
            identities,
            notice=NOTICES.get(done, ""),
            error=reason(request, refused),
        )

    @post("/password", middleware=[PASSWORD_ATTEMPTS.middleware])
    @inject
    async def change_password(
        self,
        request: Request,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        session_manager: FromDishka[SessionManager],
        sessions: FromDishka[Sessions],
        identities: FromDishka[Identities],
        db: FromDishka[AsyncSession],
        data: Annotated[PasswordForm, FormBody],
    ) -> Redirect | Template:
        """Change one's password, knowing the current one. Rate-limited like
        the login: it checks a password."""
        if problem := password_problem(user, data):
            return await self.page(db, user, sidebar, identities, error=problem)
        user.set_password(data.new)
        # Whoever else held a session (a stolen cookie, a forgotten
        # computer) is out; this device stays in with a fresh one.
        return await self.everyone_out_but_here(
            request, user, sessions, session_manager, "password"
        )

    @post("/identity", guards=[oidc_guard], middleware=[PASSWORD_ATTEMPTS.middleware])
    @inject
    async def link_identity(
        self,
        request: Request,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        identities: FromDishka[Identities],
        db: FromDishka[AsyncSession],
        data: Annotated[LinkForm, FormBody],
    ) -> Redirect | Template:
        """Link one's identity at the provider, knowing the password: a
        session alone (a borrowed computer) doesn't add a way in."""
        if not user.check_password(data.current):
            problem = "The current password is wrong."
            return await self.page(db, user, sidebar, identities, error=problem)
        return await to_provider(request, identities, link_to=user)

    @post("/identity/unlink", guards=[oidc_guard])
    @inject
    async def unlink_identity(
        self, user: FromDishka[User], identities: FromDishka[Identities]
    ) -> Redirect:
        """Unlink it, as long as a password still signs the account in."""
        if not user.has_password:
            msg = "Without a password, only this identity signs you in."
            raise ClientException(msg)
        await identities.unlink(user)
        return Redirect(path="/account/", query_params={"done": "unlinked"})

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
        request: Request,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        identities: FromDishka[Identities],
        db: FromDishka[AsyncSession],
    ) -> Template:
        """A new API token, replacing any other, that writes if `writes` is
        checked. Shown once, on this answer: never in a URL, and only its
        hash is stored."""
        token = await Tokens(db).issue(
            user,
            days=TOKEN_DAYS,
            writes=(await request.form()).get("writes") == "on",
            by=user.subject_id,
        )
        return await self.page(db, user, sidebar, identities, token=token)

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
        a field per project they can read (report-<id>: daily, weekly,
        monthly, or empty for none). A new report's first goes the next
        morning, Monday or 1st: the day it is asked for counts as sent."""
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
        db: FromDishka[AsyncSession],
    ) -> Redirect:
        await Tokens(db).revoke(user)
        return Redirect(path="/account/", query_params={"done": "revoked"})
