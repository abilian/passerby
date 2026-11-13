"""Public pages and static files, over HTTP."""

from __future__ import annotations

import pytest
from litestar.testing import AsyncTestClient

pytestmark = pytest.mark.anyio

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


@pytest.mark.parametrize("path", ["/favicon.png", "/favicon.ico"])
async def test_favicon_is_a_cacheable_png(litestar_app, path: str) -> None:
    async with AsyncTestClient(app=litestar_app) as client:
        response = await client.get(path)

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content.startswith(PNG_SIGNATURE)
    assert "max-age=604800" in response.headers["cache-control"]
    assert response.headers["etag"].startswith('"')


@pytest.mark.parametrize("path", ["/favicon.png", "/t.js"])
async def test_unchanged_static_files_are_not_sent_again(
    litestar_app, path: str
) -> None:
    async with AsyncTestClient(app=litestar_app) as client:
        etag = (await client.get(path)).headers["etag"]
        same = await client.get(path, headers={"if-none-match": etag})
        weak = await client.get(path, headers={"if-none-match": f'"x", W/{etag}'})
        other = await client.get(path, headers={"if-none-match": '"stale"'})

    assert (same.status_code, same.content) == (304, b"")
    assert same.headers["etag"] == etag
    assert weak.status_code == 304
    assert other.status_code == 200
    assert other.content
