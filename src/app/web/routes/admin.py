"""Administration: the instance's health, for staff; its users and its
filtering rules (hosting networks, countries, referrer spam), for
administrators (superusers)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any, Literal
from uuid import UUID  # noqa: TC003 - Litestar reads it at runtime

from dishka.integrations.litestar import FromDishka, inject
from litestar import Controller, get, post
from litestar.exceptions import (
    NotFoundException,
    PermissionDeniedException,
)
from litestar.params import FromPath  # noqa: TC002 - Litestar reads it at runtime
from litestar.response import Redirect, Template
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: TC002 - Dishka

from app.accounts.models import Role, User, users_by_email
from app.accounts.sessions import Sessions  # noqa: TC001 - Dishka
from app.accounts.users import UserError, create_user, generated_password
from app.config import Settings  # noqa: TC001 - Dishka
from app.db import utcnow
from app.filtering.models import BlockedCountry, HostingNetwork, SpamReferrer
from app.filtering.rules import (
    HOSTING_ASNS,
    SPAM_DOMAINS,
    add_hosting_network,
    add_spam_referrer,
)
from app.housekeeping.health import instance_checks, instance_facts
from app.projects.models import Project
from app.tracking.geoip import GeoIP  # noqa: TC001 - Dishka
from app.web.auth.guards import staff_guard, superuser_guard
from app.web.forms import (
    FormBody,
    FormError,
    parse_asn,
    parse_country_codes,
    parse_domain,
)
from app.web.ui import Sidebar  # noqa: TC001 - Dishka

Action = Literal["deactivate", "reactivate", "promote", "demote"]


@dataclass
class NewUserForm:
    email: str
    username: str = ""
    superuser: str = ""  # a checkbox: absent when unticked


async def users_page(
    db: AsyncSession, user: User, sidebar: Sidebar, **context: Any
) -> Template:
    """Every user, with how many projects each owns."""
    owned = dict(
        (
            await db.execute(
                select(Project.owner_id, func.count(Project.id)).group_by(
                    Project.owner_id
                )
            )
        )
        .tuples()
        .all()  # a list: dict() would take the result, which has keys(), for a mapping
    )
    users = list(await db.scalars(users_by_email()))
    return Template(
        "admin/users.html",
        context={
            "user": user,
            "sidebar": sidebar,
            "users": users,
            "owned": owned,
            **context,
        },
        status_code=400 if context.get("error") else 200,
    )


@dataclass
class NetworkForm:
    asn: str
    org: str = ""


@dataclass
class CountryForm:
    codes: str  # one or more ISO codes, comma-separated


@dataclass
class DomainForm:
    domain: str


RULES_PAGE = "/admin/rules/"


async def rules_page(
    db: AsyncSession, user: User, sidebar: Sidebar, **context: Any
) -> Template:
    """What the instance leaves out of every project's reports, beyond the
    shipped lists, and the projects' own lists."""
    context |= {
        "user": user,
        "sidebar": sidebar,
        "shipped_networks": len(HOSTING_ASNS),
        "shipped_domains": len(SPAM_DOMAINS),
        "networks": list(
            await db.scalars(select(HostingNetwork).order_by(HostingNetwork.asn))
        ),
        "countries": list(
            await db.scalars(select(BlockedCountry).order_by(BlockedCountry.code))
        ),
        "domains": list(
            await db.scalars(select(SpamReferrer).order_by(SpamReferrer.domain))
        ),
        "projects": list(
            await db.scalars(
                select(Project)
                .where(
                    (Project.excluded_asns != "") | (Project.blocked_countries != "")
                )
                .order_by(Project.name)
            )
        ),
    }
    status = 400 if context.get("error") else 200
    return Template("admin/rules.html", context=context, status_code=status)


async def apply(action: Action, target: User, sessions: Sessions) -> None:
    """Change a user's standing. An administrator is staff too. A
    deactivated account's sessions end."""
    if action in {"deactivate", "reactivate"}:
        target.is_active = action == "reactivate"
        if not target.is_active:
            await sessions.end_all(target)
    elif action == "promote":
        target.grant(Role.SUPERUSER)
    else:  # demote: staff no more either
        target.revoke(Role.SUPERUSER)
        target.revoke(Role.STAFF)


class AdminController(Controller):
    path = "/admin"
    guards = [staff_guard]  # noqa: RUF012
    include_in_schema = False  # pages, not the API: /docs is the API's

    @get("/health/")
    @inject
    async def health(
        self,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        db: FromDishka[AsyncSession],
        settings: FromDishka[Settings],
        geoip: FromDishka[GeoIP],
    ) -> Template:
        """Is every moving part of the instance working?"""
        context = {
            "user": user,
            "sidebar": sidebar,
            "checks": await instance_checks(db, settings, geoip, utcnow()),
            "facts": await instance_facts(db),
        }
        return Template("admin/health.html", context=context)

    @get("/users/", guards=[superuser_guard])
    @inject
    async def users(
        self,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        db: FromDishka[AsyncSession],
    ) -> Template:
        return await users_page(db, user, sidebar)

    @post("/users/", guards=[superuser_guard])
    @inject
    async def create(
        self,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        db: FromDishka[AsyncSession],
        data: Annotated[NewUserForm, FormBody],
    ) -> Template:
        """A new user, with a generated password shown once: the
        administrator passes it on, the user changes it."""
        password = generated_password()
        try:
            created = await create_user(
                db,
                data.email,
                password,
                username=data.username,
                superuser=bool(data.superuser),
            )
        except UserError as e:
            return await users_page(db, user, sidebar, error=str(e))
        await db.flush()
        return await users_page(
            db, user, sidebar, password_for=created, password=password
        )

    @post("/users/{user_id:uuid}/password", guards=[superuser_guard])
    @inject
    async def reset_password(
        self,
        user_id: FromPath[UUID],
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        db: FromDishka[AsyncSession],
        sessions: FromDishka[Sessions],
    ) -> Template:
        """A new generated password for someone who lost theirs, shown once."""
        target = await self.target(db, user_id, user)
        password = generated_password()
        target.set_password(password)
        # whoever had the account loses it until signing in
        await sessions.end_all(target)
        return await users_page(
            db, user, sidebar, password_for=target, password=password
        )

    @get("/rules/", guards=[superuser_guard])
    @inject
    async def rules(
        self,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        db: FromDishka[AsyncSession],
    ) -> Template:
        return await rules_page(db, user, sidebar)

    @post("/rules/networks/", guards=[superuser_guard])
    @inject
    async def add_network(
        self,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        db: FromDishka[AsyncSession],
        data: Annotated[NetworkForm, FormBody],
    ) -> Redirect | Template:
        try:
            asn = parse_asn(data.asn)
        except FormError as e:
            return await rules_page(db, user, sidebar, error=str(e), network_form=data)
        await add_hosting_network(db, asn, data.org)
        return Redirect(path=RULES_PAGE)

    @post("/rules/networks/{asn:int}/remove", guards=[superuser_guard])
    @inject
    async def remove_network(
        self, asn: FromPath[int], db: FromDishka[AsyncSession]
    ) -> Redirect:
        await db.execute(delete(HostingNetwork).where(HostingNetwork.asn == asn))
        return Redirect(path=RULES_PAGE)

    @post("/rules/countries/", guards=[superuser_guard])
    @inject
    async def add_countries(
        self,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        db: FromDishka[AsyncSession],
        data: Annotated[CountryForm, FormBody],
    ) -> Redirect | Template:
        """Block countries for every project."""
        try:
            codes = parse_country_codes(data.codes)
        except FormError as e:
            return await rules_page(db, user, sidebar, error=str(e), country_form=data)
        known = set(await db.scalars(select(BlockedCountry.code)))
        db.add_all(BlockedCountry(code=code) for code in set(codes) - known)
        return Redirect(path=RULES_PAGE)

    @post("/rules/countries/{code:str}/remove", guards=[superuser_guard])
    @inject
    async def remove_country(
        self, code: FromPath[str], db: FromDishka[AsyncSession]
    ) -> Redirect:
        await db.execute(delete(BlockedCountry).where(BlockedCountry.code == code))
        return Redirect(path=RULES_PAGE)

    @post("/rules/referrers/", guards=[superuser_guard])
    @inject
    async def add_referrer(
        self,
        user: FromDishka[User],
        sidebar: FromDishka[Sidebar],
        db: FromDishka[AsyncSession],
        data: Annotated[DomainForm, FormBody],
    ) -> Redirect | Template:
        """A referrer-spam domain, for every project: it and its subdomains."""
        try:
            domain = parse_domain(data.domain)
        except FormError as e:
            return await rules_page(db, user, sidebar, error=str(e), referrer_form=data)
        await add_spam_referrer(db, domain)
        return Redirect(path=RULES_PAGE)

    @post("/rules/referrers/{domain:str}/remove", guards=[superuser_guard])
    @inject
    async def remove_referrer(
        self, domain: FromPath[str], db: FromDishka[AsyncSession]
    ) -> Redirect:
        await db.execute(delete(SpamReferrer).where(SpamReferrer.domain == domain))
        return Redirect(path=RULES_PAGE)

    @post("/users/{user_id:uuid}/{action:str}", guards=[superuser_guard])
    @inject
    async def change(
        self,
        user_id: FromPath[UUID],
        action: FromPath[Action],
        user: FromDishka[User],
        db: FromDishka[AsyncSession],
        sessions: FromDishka[Sessions],
    ) -> Redirect:
        await apply(action, await self.target(db, user_id, user), sessions)
        return Redirect(path="/admin/users/")

    @staticmethod
    async def target(db: AsyncSession, user_id: UUID, admin: User) -> User:
        """The user acted upon; never oneself, so that no administrator
        locks themselves out."""
        target = await db.get(User, user_id)
        if target is None:
            raise NotFoundException(detail="No such user")
        if target.id == admin.id:
            raise PermissionDeniedException(
                detail="Change your own account on its page"
            )
        return target
