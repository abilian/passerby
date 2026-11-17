"""Projects' icons: their site's favicon, fetched by the server.

The browser never loads a favicon from a tracked site: the server fetches it
once and serves it from our own domain (`/projects/{id}/icon/{version}`).

Project owners choose the hostnames, so the fetcher refuses anything that
isn't a public address, after every redirect too, and keeps only bytes that
are an image by their own signature, whatever the server claims. Images
larger than an icon needs are shrunk.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import io
import ipaddress
import logging
import socket
from dataclasses import dataclass
from hashlib import sha256
from html.parser import HTMLParser
from typing import TYPE_CHECKING
from urllib.parse import urljoin, urlsplit

import httpx
from PIL import Image

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from app.projects.models import Project

log = logging.getLogger(__name__)

# Enough for any home page's <head>; more is not read.
MAX_PAGE_BYTES = 512 * 1024
# Favicons are a few kilobytes, but some sites give a 440-pixel PNG (190 KB):
# images up to this size are read, then shrunk.
MAX_ICON_BYTES = 1024 * 1024
# Icons show at 2rem at most: 64 pixels on a high-density screen.
ICON_PIXELS = 64
# Past this many pixels, a small file is a decompression bomb, not an icon.
MAX_PIXELS = 4096 * 4096
MAX_REDIRECTS = 3
TIMEOUT = httpx.Timeout(5.0)
# The whole search, whatever it tries: a project's creation waits for it.
TOTAL_TIMEOUT = 10.0
USER_AGENT = "Abilian Analytics (favicon fetcher)"

# Image formats by their first bytes. SVG has no signature: see `sniff`.
SIGNATURES = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\x00\x00\x01\x00", "image/x-icon"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"\xff\xd8\xff", "image/jpeg"),
)


class IconError(ValueError):
    """Not an image we accept; the message says why, for the owner."""


@dataclass(frozen=True)
class Icon:
    content: bytes
    media_type: str

    @property
    def version(self) -> str:
        return sha256(self.content).hexdigest()[:16]


def sniff(content: bytes) -> str | None:
    """The image type of some bytes, from their signature; None if they
    aren't an image we accept."""
    for signature, media_type in SIGNATURES:
        if content.startswith(signature):
            return media_type
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    head = content[:1024].lstrip().lower()
    if head.startswith((b"<svg", b"<?xml")) and b"<svg" in head:
        return "image/svg+xml"
    return None


def as_icon(content: bytes) -> Icon:
    """Check uploaded or fetched bytes, or raise IconError. An image larger
    than ICON_PIXELS becomes a PNG of that size; an SVG is kept as it is."""
    if len(content) > MAX_ICON_BYTES:
        msg = f"The image is too big: {MAX_ICON_BYTES // 1024} KB at most."
        raise IconError(msg)
    media_type = sniff(content)
    if media_type is None:
        msg = "Not an image: use PNG, ICO, SVG, GIF, JPEG or WebP."
        raise IconError(msg)
    if media_type == "image/svg+xml":
        return Icon(content, media_type)
    image = _decoded(content)
    if max(image.size) <= ICON_PIXELS:
        return Icon(content, media_type)
    return Icon(_shrunk(image), "image/png")


def _decoded(content: bytes) -> Image.Image:
    """The image, decoded: a broken file fails here, not in a browser."""
    try:
        image = Image.open(io.BytesIO(content))  # reads the header only
        too_large = image.width * image.height > MAX_PIXELS
        if not too_large:
            image.load()
    # Pillow's ways of saying no.
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as e:
        msg = "The image can't be read."
        raise IconError(msg) from e
    if too_large:
        msg = "The image is too large."
        raise IconError(msg)
    return image


def _shrunk(image: Image.Image) -> bytes:
    """A PNG of the image, fitting ICON_PIXELS, transparency kept."""
    image = image.convert("RGBA")
    image.thumbnail((ICON_PIXELS, ICON_PIXELS), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    image.save(out, "PNG", optimize=True)
    return out.getvalue()


def icon_hostname(project: Project) -> str | None:
    """The hostname whose favicon stands for the project: its first exact
    hostname, else the domain of its first wildcard."""
    patterns = [p.pattern for p in project.host_patterns]
    exact = [p for p in patterns if not p.startswith("*.")]
    if exact:
        return exact[0]
    return patterns[0].removeprefix("*.") if patterns else None


class _IconLinks(HTMLParser):
    """The <link rel="… icon …" href="…"> of a page, with their sizes."""

    def __init__(self) -> None:
        super().__init__()
        self.links: list[tuple[int, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "link":
            return
        attributes = {name: value or "" for name, value in attrs}
        rel = attributes.get("rel", "").lower().split()
        href = attributes.get("href", "").strip()
        if ("icon" not in rel and "apple-touch-icon" not in rel) or not href:
            return
        self.links.append((_preference(attributes, rel), href))


def _preference(attributes: dict[str, str], rel: list[str]) -> int:
    """Higher is better: a declared icon of at least 32 pixels, or an SVG
    (any size), then smaller ones, then the touch icon (big, but often
    drawn on a background)."""
    if "apple-touch-icon" in rel:
        return 1
    if "svg" in attributes.get("type", "") or attributes.get("href", "").endswith(
        ".svg"
    ):
        return 4
    sizes = attributes.get("sizes", "").lower().split()
    widths = [int(s.split("x")[0]) for s in sizes if s.split("x")[0].isdigit()]
    if widths and max(widths) >= 32:
        return 3
    return 2


def icon_links(html: str) -> list[str]:
    """A page's icon links, the best first."""
    parser = _IconLinks()
    parser.feed(html)
    ranked = sorted(enumerate(parser.links), key=lambda item: (-item[1][0], item[0]))
    return [href for _, (_, href) in ranked]


async def resolve(hostname: str) -> list[str]:
    """The addresses a hostname resolves to."""
    infos = await asyncio.get_running_loop().getaddrinfo(
        hostname, None, type=socket.SOCK_STREAM
    )
    return [str(info[4][0]) for info in infos]


async def _check_public(
    url: str, resolver: Callable[[str], Awaitable[list[str]]]
) -> str:
    """The public address to fetch a URL from; IconError for a URL that
    isn't HTTP(S) on a public address: no fetching our own server, a private
    network or a cloud metadata service for a project owner who names one as
    a hostname."""
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        msg = f"Not a web address: {url}"
        raise IconError(msg)
    try:
        # An address in the URL is checked as it is, without asking anyone.
        addresses = [str(ipaddress.ip_address(parts.hostname))]
    except ValueError:
        addresses = []
    try:
        addresses = addresses or await resolver(parts.hostname)
    except OSError as e:
        msg = f"Unknown host: {parts.hostname}"
        raise IconError(msg) from e
    if not addresses or not all(
        ipaddress.ip_address(address).is_global for address in addresses
    ):
        msg = f"Not a public address: {parts.hostname}"
        raise IconError(msg)
    return addresses[0]


def _pinned(url: str, address: str) -> tuple[str, dict[str, str], dict[str, str]]:
    """A request for `url` sent to the address that was checked: the URL
    with the address for host, the name in the Host header, and for TLS
    (`sni_hostname`, which the certificate is checked against). Resolving
    the name again on connecting would let a DNS answer that changes in
    between (rebinding) send us to an address never checked."""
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


async def _get(
    client: httpx.AsyncClient,
    url: str,
    limit: int,
    resolver: Callable[[str], Awaitable[list[str]]],
) -> tuple[bytes, str]:
    """A URL's body, up to `limit` bytes, and the URL it ended at. Redirects
    are followed by hand, so each one's target is checked too."""
    for _ in range(MAX_REDIRECTS + 1):
        pinned, headers, extensions = _pinned(url, await _check_public(url, resolver))
        async with client.stream(
            "GET", pinned, headers=headers, extensions=extensions
        ) as response:
            if response.is_redirect and "location" in response.headers:
                url = _join(url, response.headers["location"])
                continue
            response.raise_for_status()
            body = b""
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) > limit:
                    break
            return body[:limit], url
    msg = f"Too many redirects from {url}"
    raise IconError(msg)


def _join(base: str, href: str) -> str:
    """`href` read against `base`; IconError if it isn't an address."""
    try:
        return urljoin(base, href)
    except ValueError as e:  # e.g. "//[x/": an IPv6 bracket left open
        msg = f"Not a web address: {href[:80]}"
        raise IconError(msg) from e


def _data_url(href: str) -> bytes | None:
    """The bytes of a base64 `data:` URL, as some sites inline their icon."""
    header, _, payload = href.partition(",")
    if not header.startswith("data:") or not header.endswith(";base64"):
        return None
    try:
        return base64.b64decode(payload, validate=True)
    except binascii.Error:
        return None


def icon_client(
    transport: httpx.AsyncBaseTransport | None = None,
) -> httpx.AsyncClient:
    """A client for fetching favicons: short timeouts, no automatic redirects
    (see `_get`), a plain user agent naming the tool and nobody. Tests pass
    a transport."""
    return httpx.AsyncClient(
        timeout=TIMEOUT,
        follow_redirects=False,
        headers={"user-agent": USER_AGENT},
        transport=transport,
    )


async def fetch_icon(
    hostname: str,
    client: httpx.AsyncClient,
    resolver: Callable[[str], Awaitable[list[str]]] = resolve,
) -> Icon | None:
    """The favicon of a site, or None if it has none we can use.

    Reads the home page's icon links (the best first), then falls back to
    /favicon.ico. A site that is down or refuses is not an error: the project
    keeps its initial.
    """
    home = f"https://{hostname}/"
    try:
        page, home = await _get(client, home, MAX_PAGE_BYTES, resolver)
        hrefs = icon_links(page.decode("utf-8", errors="replace"))
    except (httpx.HTTPError, IconError) as e:
        log.info("No home page for %s's favicon: %s", hostname, e)
        hrefs = []

    for href in [*hrefs, "/favicon.ico"]:
        if icon := await _icon_at(client, home, href, resolver):
            return icon
    return None


async def _icon_at(
    client: httpx.AsyncClient,
    home: str,
    href: str,
    resolver: Callable[[str], Awaitable[list[str]]],
) -> Icon | None:
    """The icon a link on the home page points to (or holds, in a `data:`
    URL), if it is one."""
    url = href
    try:
        url = _join(home, href)
        content = _data_url(url)
        if content is None:
            # One byte over the limit, so `as_icon` sees a too-big icon as such.
            content, _ = await _get(client, url, MAX_ICON_BYTES + 1, resolver)
        return as_icon(content)
    except (httpx.HTTPError, IconError) as e:
        log.info("No usable favicon at %s: %s", url[:80], e)
        return None


def set_icon(project: Project, icon: Icon | None, *, uploaded: bool) -> None:
    """Give a project an icon, or take it away (None)."""
    project.icon = icon.content if icon else None
    project.icon_type = icon.media_type if icon else ""
    project.icon_version = icon.version if icon else ""
    project.icon_uploaded = uploaded and icon is not None


class IconFetcher:
    """Fetches projects' favicons. One per application, sharing its client;
    the tests give it one that never reaches the network."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        resolver: Callable[[str], Awaitable[list[str]]] = resolve,
    ) -> None:
        self.client = client
        self.resolver = resolver

    async def fetch(self, hostname: str) -> Icon | None:
        """A site's favicon, giving up after TOTAL_TIMEOUT seconds."""
        try:
            return await asyncio.wait_for(
                fetch_icon(hostname, self.client, self.resolver), TOTAL_TIMEOUT
            )
        except TimeoutError:
            log.info("Gave up on %s's favicon after %ss", hostname, TOTAL_TIMEOUT)
            return None

    async def refresh(self, project: Project) -> None:
        """Fetch the project's favicon again, unless its owner uploaded one."""
        if project.icon_uploaded or not (hostname := icon_hostname(project)):
            return
        set_icon(project, await self.fetch(hostname), uploaded=False)
