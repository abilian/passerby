"""Fetching a site's favicon, safely. No network: a mock transport and a
fake resolver stand for the web."""

from __future__ import annotations

import base64
import io

import httpx
import pytest
from PIL import Image

from passerby.projects.icons import (
    ICON_PIXELS,
    MAX_ICON_BYTES,
    IconError,
    IconFetcher,
    UnreachableError,
    as_icon,
    fetch_icon,
    icon_client,
    icon_hostname,
    icon_links,
    set_icon,
    sniff,
)
from passerby.projects.models import HostPattern, Project
from tests.images import image

pytestmark = pytest.mark.anyio

PNG = image(16)
ICO = image(16, "ICO")
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"></svg>'


async def public(hostname: str) -> list[str]:
    return ["93.184.215.14"]


def web(
    pages: dict[str, tuple[int, bytes, dict[str, str]]],
) -> tuple[list[str], httpx.AsyncClient]:
    """A client answering from `pages` (URL -> status, body, headers), and the
    list of URLs it was asked for."""
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        # Sent to the checked address; the site's name is in the Host header.
        url = str(request.url.copy_with(host=request.headers["host"]))
        asked.append(url)
        status, body, headers = pages.get(url, (404, b"", {}))
        return httpx.Response(status, content=body, headers=headers)

    return asked, icon_client(transport=httpx.MockTransport(answer))


def page(head: str) -> tuple[int, bytes, dict[str, str]]:
    return 200, f"<html><head>{head}</head></html>".encode(), {}


@pytest.mark.parametrize(
    ("content", "media_type"),
    [
        (PNG, "image/png"),
        (ICO, "image/x-icon"),
        (SVG, "image/svg+xml"),
        (b'<?xml version="1.0"?>\n<svg></svg>', "image/svg+xml"),
        (b"GIF89a...", "image/gif"),
        (b"RIFF\0\0\0\0WEBPVP8 ", "image/webp"),
        (b"<!doctype html><html>", None),
        (b"", None),
    ],
)
def test_sniff(content: bytes, media_type: str | None) -> None:
    assert sniff(content) == media_type


def test_an_icon_must_be_an_image() -> None:
    assert as_icon(PNG) == as_icon(PNG)  # small: kept as it is
    assert as_icon(PNG).content == PNG
    assert as_icon(SVG).content == SVG
    with pytest.raises(IconError, match="too big"):
        as_icon(PNG + b"\0" * MAX_ICON_BYTES)
    with pytest.raises(IconError, match="Not an image"):
        as_icon(b"<html>")
    with pytest.raises(IconError, match="can't be read"):
        as_icon(b"\x89PNG\r\n\x1a\n" + b"\0" * 40)  # a signature, then nothing


@pytest.mark.parametrize("image_format", ["PNG", "ICO", "GIF", "JPEG", "WEBP"])
def test_a_large_image_is_shrunk(image_format: str) -> None:
    icon = as_icon(image(440, image_format))

    assert icon.media_type == "image/png"
    with Image.open(io.BytesIO(icon.content)) as shrunk:
        assert shrunk.size == (ICON_PIXELS, ICON_PIXELS)


def test_a_decompression_bomb_is_refused() -> None:
    """A few kilobytes that would decode to 100 megabytes."""
    out = io.BytesIO()
    Image.new("1", (5_000, 5_000)).save(out, "PNG")

    with pytest.raises(IconError, match="too large"):
        as_icon(out.getvalue())


def test_icon_links_best_first() -> None:
    html = """
      <link rel="apple-touch-icon" href="/touch.png">
      <link rel="icon" href="/16.png" sizes="16x16">
      <link rel="shortcut icon" href="/64.png" sizes="64x64">
      <link rel="icon" type="image/svg+xml" href="/icon.svg">
      <link rel="stylesheet" href="/style.css">
    """
    assert icon_links(html) == ["/icon.svg", "/64.png", "/16.png", "/touch.png"]


def test_icon_hostname() -> None:
    def project(*patterns: str) -> Project:
        return Project(
            name="p", host_patterns=[HostPattern(pattern=p) for p in patterns]
        )

    assert icon_hostname(project("*.abilian.com", "abilian.com")) == "abilian.com"
    assert icon_hostname(project("*.lab.example.com")) == "lab.example.com"
    assert icon_hostname(project()) is None


async def test_the_declared_icon() -> None:
    asked, client = web(
        {
            "https://example.com/": page('<link rel="icon" href="/static/fav.png">'),
            "https://example.com/static/fav.png": (200, PNG, {}),
        }
    )
    async with client:
        icon = await fetch_icon("example.com", client, public)

    assert icon is not None
    assert icon.media_type == "image/png"
    assert asked == ["https://example.com/", "https://example.com/static/fav.png"]


async def test_falls_back_to_favicon_ico_past_a_bad_link() -> None:
    links = '<link rel="icon" href="/oops"><link rel="icon" href="//[x/i.png">'
    _, client = web(
        {
            "https://example.com/": page(links),
            "https://example.com/oops": (200, b"<html>not found</html>", {}),
            "https://example.com/favicon.ico": (200, ICO, {}),
        }
    )
    async with client:
        icon = await fetch_icon("example.com", client, public)

    assert icon is not None
    assert icon.media_type == "image/x-icon"


async def test_an_inline_icon() -> None:
    inline = "data:image/png;base64," + base64.b64encode(PNG).decode()
    asked, client = web(
        {"https://example.com/": page(f'<link rel="icon" href="{inline}">')}
    )
    async with client:
        icon = await fetch_icon("example.com", client, public)

    assert icon is not None
    assert icon.content == PNG
    assert asked == ["https://example.com/"]


async def test_follows_redirects() -> None:
    _, client = web(
        {
            "https://example.com/": (
                301,
                b"",
                {"location": "https://www.example.com/"},
            ),
            "https://www.example.com/": page('<link rel="icon" href="fav.svg">'),
            "https://www.example.com/fav.svg": (200, SVG, {}),
        }
    )
    async with client:
        icon = await fetch_icon("example.com", client, public)

    assert icon is not None
    assert icon.media_type == "image/svg+xml"


async def test_a_redirect_to_nowhere() -> None:
    _, client = web(
        {
            "https://example.com/": (301, b"", {"location": "http://[x/"}),
            "https://example.com/favicon.ico": (200, ICO, {}),
        }
    )
    async with client:
        icon = await fetch_icon("example.com", client, public)

    assert icon is not None


async def test_no_icon_at_all() -> None:
    _, client = web({"https://example.com/": page("")})
    async with client:
        assert await fetch_icon("example.com", client, public) is None


async def test_a_site_that_is_down() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        msg = "refused"
        raise httpx.ConnectError(msg, request=request)

    async with icon_client(transport=httpx.MockTransport(refuse)) as client:
        with pytest.raises(UnreachableError):
            await fetch_icon("example.com", client, public)


async def test_a_site_that_is_down_keeps_its_icon() -> None:
    """Whether it has one is unknown: refreshed then, it would lose it."""

    def refuse(request: httpx.Request) -> httpx.Response:
        msg = "refused"
        raise httpx.ConnectError(msg, request=request)

    project = Project(name="p", host_patterns=[HostPattern(pattern="example.com")])
    set_icon(project, as_icon(ICO), uploaded=False)
    async with icon_client(transport=httpx.MockTransport(refuse)) as client:
        await IconFetcher(client, public).refresh(project)

    assert project.icon_type == "image/x-icon"


async def test_never_fetches_a_private_address() -> None:
    async def internal(hostname: str) -> list[str]:
        return ["10.0.0.5"]

    asked, client = web({"https://intranet.example.com/": page("")})
    async with client:
        with pytest.raises(UnreachableError):
            await fetch_icon("intranet.example.com", client, internal)

    assert asked == []


async def test_never_follows_a_redirect_to_a_private_address() -> None:
    async def resolver(hostname: str) -> list[str]:
        return ["127.0.0.1"] if hostname == "localhost" else ["93.184.215.14"]

    asked, client = web(
        {
            "https://example.com/": page('<link rel="icon" href="/fav.png">'),
            "https://example.com/fav.png": (
                302,
                b"",
                {"location": "http://localhost:5000/admin"},
            ),
            "https://example.com/favicon.ico": (
                302,
                b"",
                {"location": "http://169.254.169.254/latest/meta-data/"},
            ),
        }
    )
    async with client:
        icon = await fetch_icon("example.com", client, resolver)

    assert icon is None
    assert not any("localhost" in url or "169.254" in url for url in asked)


async def test_the_request_goes_to_the_address_checked() -> None:
    """Not to whatever the name resolves to next (DNS rebinding)."""
    sent: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(404)

    async with icon_client(transport=httpx.MockTransport(answer)) as client:
        await fetch_icon("example.com", client, public)

    first = sent[0]
    assert first.url.host == "93.184.215.14"
    assert first.headers["host"] == "example.com"
    assert first.extensions["sni_hostname"] == "example.com"
