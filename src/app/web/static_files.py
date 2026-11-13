"""The few static files the app serves itself, with HTTP caching.

Each file is read once. Browsers keep it for `max_age` seconds without
asking again; after that they revalidate with If-None-Match and get a
bodiless 304 when it hasn't changed. (Litestar sets ETags on files but
doesn't answer conditional requests.)
"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

from litestar import Response
from litestar.status_codes import HTTP_304_NOT_MODIFIED

if TYPE_CHECKING:
    from litestar import Request

STATIC_DIR = Path(__file__).parent / "static"


@dataclass(frozen=True)
class StaticFile:
    content: bytes
    media_type: str
    etag: str
    max_age: int

    @classmethod
    def load(cls, name: str, media_type: str, max_age: int) -> StaticFile:
        content = (STATIC_DIR / name).read_bytes()
        etag = f'"{sha256(content).hexdigest()[:20]}"'
        return cls(content, media_type, etag, max_age)

    def response(self, request: Request) -> Response[bytes]:
        headers = {
            "cache-control": f"public, max-age={self.max_age}",
            "etag": self.etag,
        }
        if self.etag in _etags(request.headers.get("if-none-match", "")):
            return Response(b"", status_code=HTTP_304_NOT_MODIFIED, headers=headers)
        return Response(self.content, media_type=self.media_type, headers=headers)


def _etags(header: str) -> set[str]:
    """The ETags of an If-None-Match header, weak ones included."""
    return {tag.strip().removeprefix("W/") for tag in header.split(",")}
