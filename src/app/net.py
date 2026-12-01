"""Requests the server makes to addresses its users chose: favicons, site
checks, webhooks. Only to public addresses: no reaching the server itself,
a private network or a cloud metadata service through a name that resolves
there. Each request goes to the address checked, so that a DNS answer that
changes in between (rebinding) can't send it elsewhere.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import httpx

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable


class NotPublic(httpx.ConnectError):
    """An address the server won't request: an httpx error, so that callers
    take it as a site that can't be reached."""


async def resolve(hostname: str) -> list[str]:
    """The addresses a hostname resolves to."""
    infos = await asyncio.get_running_loop().getaddrinfo(
        hostname, None, type=socket.SOCK_STREAM
    )
    return [str(info[4][0]) for info in infos]


async def public_address(
    url: str, resolver: Callable[[str], Awaitable[list[str]]] = resolve
) -> str:
    """The public address to request a URL from; NotPublic for a URL that
    isn't HTTP(S) on a public address."""
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        msg = f"Not a web address: {url}"
        raise NotPublic(msg)
    try:
        # An address in the URL is checked as it is, without asking anyone.
        addresses = [str(ipaddress.ip_address(parts.hostname))]
    except ValueError:
        addresses = []
    try:
        addresses = addresses or await resolver(parts.hostname)
    except OSError as e:
        msg = f"Unknown host: {parts.hostname}"
        raise NotPublic(msg) from e
    if not addresses or not all(
        ipaddress.ip_address(address).is_global for address in addresses
    ):
        msg = f"Not a public address: {parts.hostname}"
        raise NotPublic(msg)
    return addresses[0]


def pinned(url: str, address: str) -> tuple[str, dict[str, str], dict[str, str]]:
    """A request for `url` sent to the address that was checked: the URL
    with the address for host, the name in the Host header, and for TLS
    (`sni_hostname`, which the certificate is checked against)."""
    parts = urlsplit(url)
    host = f"[{address}]" if ":" in address else address
    if parts.port:
        host += f":{parts.port}"
    name = parts.netloc.rpartition("@")[2]
    return (
        parts._replace(netloc=host).geturl(),
        {"host": name},
        {"sni_hostname": parts.hostname or ""},
    )


class PublicOnly(httpx.AsyncBaseTransport):
    """A transport that sends each request, redirects included, to the
    public address its name resolves to, and refuses the others (NotPublic).

    `own`, the app's address (PUBLIC_URL), is requested as it is: a demo on
    this machine watches its own health page, on loopback. Asking the app
    reaches nothing that anyone couldn't.
    """

    def __init__(
        self,
        inner: httpx.AsyncBaseTransport | None = None,
        resolver: Callable[[str], Awaitable[list[str]]] = resolve,
        own: str = "",
    ) -> None:
        self.inner = inner or httpx.AsyncHTTPTransport()
        self.resolver = resolver
        self.own = httpx.URL(own).join("/") if own else None

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.join("/") == self.own:
            return await self.inner.handle_async_request(request)
        url = str(request.url)
        try:
            address = await public_address(url, self.resolver)
        except NotPublic as e:
            raise NotPublic(str(e), request=request) from e
        target, headers, extensions = pinned(url, address)
        request.url = httpx.URL(target)
        request.headers.update(headers)
        request.extensions = {**request.extensions, **extensions}
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self.inner.aclose()
