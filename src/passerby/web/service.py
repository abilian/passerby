"""The web app as a Myxo service (`web`): Litestar, served by Myxo's ASGI
server, in the process that also runs the background jobs (`layout.toml`)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import msgspec
from myxo import Service
from myxo.transport import serve_asgi

from passerby.web.main import access_log, create_app
from passerby.worker import quiet_libraries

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
        quiet_libraries()
        app = create_app()
        # Around the whole app: Litestar's own middleware misses the paths
        # that match no route.
        served = access_log(app) if app.state.settings.debug else app
        await serve_asgi(
            served,
            (config.host, config.port),
            ready,
            self.runtime.stopping.set,
        )
