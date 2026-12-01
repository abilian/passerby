"""The browser's way to the identity provider and back (passerby.accounts.oidc):
the state it keeps meanwhile, and the page it ends up on if refused."""

from __future__ import annotations

from typing import TYPE_CHECKING

from litestar.exceptions import NotFoundException
from litestar.response import Redirect

from passerby.accounts.oidc import REASONS, SignInRefusedError

from .guards import get_current_user

if TYPE_CHECKING:
    from litestar import Request
    from litestar.connection import ASGIConnection
    from litestar.handlers import BaseRouteHandler

    from passerby.accounts.models import User
    from passerby.accounts.oidc import Identities

# The sign-in under way, until its callback. SameSite=Lax: sent with the
# provider's redirect, a top-level navigation.
STATE_COOKIE = "aa_oidc_state"
STATE_PATH = "/auth/oidc"
STATE_AGE = 600  # as long as NeoZen keeps it


def oidc_guard(connection: ASGIConnection, _: BaseRouteHandler) -> None:
    """Without an identity provider, its routes aren't there."""
    if not connection.app.state.settings.oidc_issuer:
        raise NotFoundException


def set_state(request: Request, response: Redirect, state: str) -> None:
    """Keep the state in the browser; an empty one ends it."""
    response.set_cookie(
        key=STATE_COOKIE,
        value=state,
        max_age=STATE_AGE if state else 0,
        path=STATE_PATH,
        httponly=True,
        samesite="lax",
        secure=not request.app.state.settings.debug,
    )


async def to_provider(
    request: Request, identities: Identities, *, link_to: User | None = None
) -> Redirect:
    """Off to the identity provider, or to the reason why not."""
    try:
        begun = await identities.begin(link_to=link_to)
    except SignInRefusedError as refused:
        return to_reason(request, refused)
    response = Redirect(path=begun.authorization_url)
    set_state(request, response, begun.state)
    return response


def to_reason(request: Request, refused: SignInRefusedError) -> Redirect:
    """The page that says why: the account's for those signed in, else the
    sign-in page. A redirect, so that reloading it asks the provider nothing
    (and the code leaves the address bar)."""
    page = "/account/" if get_current_user(request) else "/auth/login"
    return Redirect(path=page, query_params={"refused": refused.reason})


def reason(request: Request, refused: str) -> str:
    """What a refusal named in an address says; nothing for any other text."""
    name = request.app.state.settings.oidc_name
    return next(
        (text.format(name=name) for r, text in REASONS.items() if r == refused), ""
    )
