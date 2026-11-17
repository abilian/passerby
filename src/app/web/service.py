"""The web app as a Myxo service (`web`): Litestar, served by Myxo's ASGI
server, in the process that also runs the background jobs (`layout.toml`)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import msgspec
from myxo import Service
from myxo.transport import serve_asgi

from app.web.main import create_app

if TYPE_CHECKING:
    from collections.abc import Callable


class WebConfig(msgspec.Struct, forbid_unknown_fields=True):
    host: str = "127.0.0.1"
    port: int = 5000


class Web(Service):
    name = "web"
    Config = WebConfig

    async def run(self, ready: Callable[[], None]) -> None:
        config: WebConfig = self.config
        await serve_asgi(
            create_app(),
            (config.host, config.port),
            ready,
            self.runtime.stopping.set,
        )
