"""Requests other sites make in a user's name, and the headers every
response carries."""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from litestar.datastructures import Headers, MutableScopeHeaders
from litestar.enums import ScopeType
from litestar.response.base import ASGIResponse
from python_ipware import IpWare

if TYPE_CHECKING:
    from litestar import Request
    from litestar.types import ASGIApp, Message, Receive, Scope, Send

    from app.tracking.ingest import IPAddress

# Trust only the address our reverse proxy appends to X-Forwarded-For (the
# right-most): anything before it was written by the client, so a bot could
# claim a residential address and slip past the datacenter rule.
# ponytail: assumes exactly one proxy (Hop3's nginx); behind a CDN as well,
# the right-most entry is the CDN's, and this needs a setting.
# Only X-Forwarded-For, then the connection's own address: ipware's default
# list goes on to headers the client writes (X-Real-IP, CF-Connecting-IP…)
# when the forwarded address isn't a public one.
IPWARE = IpWare(precedence=("X_FORWARDED_FOR", "REMOTE_ADDR"), proxy_count=0)


def get_client_ip(request: Request) -> IPAddress | None:
    """Best guess at the client IP, honouring proxy headers."""
    # ipware wants a WSGI-style META dict: uppercase str keys, REMOTE_ADDR.
    meta = {name.upper(): value for name, value in request.headers.items()}
    if request.client:
        meta["REMOTE_ADDR"] = request.client.host
    ip, _ = IPWARE.get_client_ip(meta=meta)
    return ip


def client_key(request: Request) -> str:
    """Whom a rate limit counts: the client's address."""
    return str(get_client_ip(request) or "unknown")


UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
# Sent from the sites we measure, by design: the tracker's hits.
CROSS_SITE_PATHS = frozenset({"/t"})

# No page of the app belongs in another's frame (its forms delete projects);
# no file is to be read as another type than it says; links to other sites
# don't tell them which page of the app they were on.
SECURITY_HEADERS = {
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}


async def add_security_headers(message: Message, scope: Scope) -> None:
    """A `before_send` hook: every response gets SECURITY_HEADERS, error
    pages and redirects included (layered response headers skip those),
    unless it set its own. A page that names who may frame it (a share
    link's embed, by its CSP's frame-ancestors) isn't refused all frames."""
    if message["type"] != "http.response.start":
        return
    headers = MutableScopeHeaders.from_message(message)
    framed = "frame-ancestors" in headers.get("content-security-policy", "")
    for name, value in SECURITY_HEADERS.items():
        if name == "X-Frame-Options" and framed:
            continue
        if name not in headers:
            headers[name] = value


def is_cross_site(headers: Headers) -> bool:
    """A browser says where a request comes from: `Sec-Fetch-Site` in
    current browsers, `Origin` in older ones. With neither, it isn't a
    browser's (a script, curl), and carries no session cookie to abuse.

    The session cookie is SameSite=Lax, which other sites under the same
    domain (other apps on the same PaaS) still get sent along with their
    forms: "same-site" is refused too.
    """
    site = headers.get("sec-fetch-site")
    if site is not None:
        return site not in {"same-origin", "none"}
    origin = headers.get("origin")
    if origin is None:
        return False
    try:
        return urlsplit(origin).netloc != headers.get("host", "")
    except ValueError:  # not an address, so not ours either
        return True


class CrossSiteMiddleware:
    """Refuses unsafe requests from other sites (CSRF), but the tracker's.
    (The API only reads: no unsafe method to exempt.)"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] == ScopeType.HTTP
            and scope["method"] in UNSAFE_METHODS
            and scope["path"] not in CROSS_SITE_PATHS
        ):
            headers = Headers.from_scope(scope)
            if is_cross_site(headers):
                refused = ASGIResponse(
                    body=b"Cross-site request refused",
                    status_code=403,
                    media_type="text/plain; charset=utf-8",
                )
                await refused(scope, receive, send)
                return
        await self.app(scope, receive, send)
