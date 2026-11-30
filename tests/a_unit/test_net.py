"""Requests to addresses users chose: only public ones, each sent to the
address checked."""

from __future__ import annotations

import httpx
import pytest

from app.net import NotPublic, PublicOnly

pytestmark = pytest.mark.anyio


async def resolver(hostname: str) -> list[str]:
    return {
        "public.example.com": ["93.184.215.14"],
        "inside.example.com": ["10.0.0.5"],
        "both.example.com": ["93.184.215.14", "127.0.0.1"],
    }[hostname]


def client(sent: list[httpx.Request]) -> httpx.AsyncClient:
    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200)

    inner = httpx.MockTransport(handle)
    return httpx.AsyncClient(transport=PublicOnly(inner, resolver))


async def test_a_public_address_is_requested_at_the_address_checked() -> None:
    sent: list[httpx.Request] = []
    async with client(sent) as http:
        await http.post("https://public.example.com:8443/hook", json={"text": "x"})

    [request] = sent
    assert str(request.url) == "https://93.184.215.14:8443/hook"
    assert request.headers["host"] == "public.example.com:8443"
    assert request.extensions["sni_hostname"] == "public.example.com"


@pytest.mark.parametrize(
    "url",
    [
        "http://inside.example.com/",
        "http://both.example.com/",  # one private address is one too many
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]:5000/",
    ],
)
async def test_other_addresses_are_refused_as_unreachable(url: str) -> None:
    sent: list[httpx.Request] = []
    async with client(sent) as http:
        with pytest.raises(NotPublic) as refused:
            await http.get(url)

    assert isinstance(refused.value, httpx.HTTPError)  # what callers catch
    assert sent == []
