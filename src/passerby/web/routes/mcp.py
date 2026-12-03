"""An MCP server (modelcontextprotocol.io), for AI assistants to read the
reports: JSON-RPC over HTTP, one POST per message, answered with JSON (the
"Streamable HTTP" transport, without its optional event stream). Same
bearer token as the API, and the same projects; it only reads."""

from __future__ import annotations

from importlib.metadata import version
from typing import TYPE_CHECKING, Any
from uuid import UUID

from dishka.integrations.litestar import FromDishka, inject
from litestar import Controller, Request, Response, post
from litestar.exceptions import HTTPException
from litestar.serialization import encode_json, get_serializer
from litestar.status_codes import HTTP_202_ACCEPTED
from sqlalchemy import select

from passerby.accounts.models import User  # noqa: TC001 - Dishka
from passerby.accounts.roles import Permission
from passerby.organizations.access import Access  # noqa: TC001 - Dishka
from passerby.projects.models import Project
from passerby.reporting.filters import NO_FILTERS
from passerby.reporting.models import Funnel, Goal
from passerby.reporting.periods import Period
from passerby.reporting.stats import AsyncStatsService  # noqa: TC001 - Dishka
from passerby.web.auth.api_auth import api_auth_guard
from passerby.web.auth.guards import get_project
from passerby.web.pages import TABLES, table_named
from passerby.web.routes.api import (
    DEFAULT_PERIOD,
    funnel_json,
    goal_json,
    requested_period,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

# The versions of the protocol this server speaks; the latest unless the
# client asks for another of them.
VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
ENCODERS: Mapping[Any, Callable[[Any], Any]] = {Goal: goal_json, Funnel: funnel_json}
PERIOD = {
    "start": {
        "type": "string",
        "description": "ISO date or datetime, UTC unless an offset is given; "
        "default: 30 days before end",
    },
    "end": {"type": "string", "description": "ISO date or datetime; default: now"},
}
PROJECT = {"project_id": {"type": "string", "description": "From list_projects"}}
TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_projects",
        "description": "The projects the user sets up, with their visits, page "
        "views, bounce rate and visit duration over the last 30 days.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_stats",
        "description": "Every figure of a project's report over a period, "
        "against the period before: visits, page views, top pages, "
        "referrers, countries, devices, goals, funnels.",
        "inputSchema": {
            "type": "object",
            "properties": PROJECT | PERIOD,
            "required": ["project_id"],
        },
    },
    {
        "name": "get_table",
        "description": "One of a project's report tables in full, the most "
        "frequent first, 100 rows a page.",
        "inputSchema": {
            "type": "object",
            "properties": PROJECT
            | PERIOD
            | {
                "table": {"type": "string", "enum": list(TABLES)},
                "page": {"type": "integer", "minimum": 1},
            },
            "required": ["project_id", "table"],
        },
    },
]


NAMES = {tool["name"] for tool in TOOLS}


class RpcError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


def answer(
    id_: Any, result: Any = None, error: RpcError | None = None
) -> Response[bytes]:
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": id_}
    if error is None:
        body["result"] = result
    else:
        body["error"] = {"code": error.code, "message": error.message}
    return Response(encode_json(body), media_type="application/json")


class Tools:
    """The tools, for one user, by name."""

    def __init__(self, user: User, access: Access, stats: AsyncStatsService) -> None:
        self.user, self.access, self.stats = user, access, stats

    async def call(self, name: str, args: dict[str, Any]) -> Any:
        if name not in NAMES:
            raise RpcError(-32602, f"No tool named {name!r}")
        return await getattr(self, name)(args)

    async def project(self, args: dict[str, Any]) -> Any:
        try:
            project_id = UUID(str(args.get("project_id", "")))
        except ValueError as e:
            raise RpcError(-32602, "project_id: a project's id") from e
        return await get_project(self.access, project_id, self.user, Permission.UPDATE)

    def period(self, args: dict[str, Any]) -> Period:
        return requested_period(
            str(args.get("start", "")), str(args.get("end", "")), self.stats.now
        )

    async def list_projects(self, _: dict[str, Any]) -> Any:
        projects = list(
            await self.stats.session.scalars(
                select(Project)
                .where(await self.access.projects(self.user, Permission.UPDATE))
                .order_by(Project.name)
            )
        )
        summaries = await self.stats.get_summaries(
            projects, Period.last(DEFAULT_PERIOD, self.stats.now)
        )
        return [
            {"id": str(p.id), "name": p.name, "last_30_days": summaries[p.id]}
            for p in projects
        ]

    async def get_stats(self, args: dict[str, Any]) -> Any:
        project = await self.project(args)
        return await self.stats.get_stats(project, self.period(args))

    async def get_table(self, args: dict[str, Any]) -> Any:
        project = await self.project(args)
        page = args.get("page", 1)
        if not isinstance(page, int) or page < 1:
            raise RpcError(-32602, "page: 1 or more")
        return await self.stats.get_breakdown(
            project,
            self.period(args),
            NO_FILTERS,
            table_named(str(args.get("table", ""))),
            "",
            page,
            "previous",
        )


class McpController(Controller):
    path = "/mcp"
    guards = [api_auth_guard]  # noqa: RUF012
    include_in_schema = False

    @post("/", status_code=200)
    @inject
    async def message(
        self,
        request: Request,
        user: FromDishka[User],
        access: FromDishka[Access],
        stats: FromDishka[AsyncStatsService],
    ) -> Response[bytes]:
        """One JSON-RPC message: a request gets its answer, a notification
        none."""
        message = await request.json()
        if not isinstance(message, dict) or "method" not in message:
            return answer(None, error=RpcError(-32600, "Not a JSON-RPC request"))
        if "id" not in message:  # a notification: initialized, cancelled
            return Response(b"", status_code=HTTP_202_ACCEPTED)
        id_, params = message["id"], message.get("params") or {}
        try:
            return answer(
                id_,
                await self.handle(
                    message["method"], params, Tools(user, access, stats)
                ),
            )
        except RpcError as e:
            return answer(id_, error=e)

    async def handle(self, method: str, params: dict[str, Any], tools: Tools) -> Any:
        if method == "initialize":
            asked = params.get("protocolVersion")
            return {
                "protocolVersion": asked if asked in VERSIONS else VERSIONS[0],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "passerby", "version": version("passerby")},
                "instructions": "Web analytics: list_projects first, then "
                "get_stats or get_table with a project's id.",
            }
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": TOOLS}
        if method == "tools/call":
            try:
                found = await tools.call(
                    params.get("name", ""), params.get("arguments") or {}
                )
            except HTTPException as e:  # a project not found, a bad period
                text, failed = e.detail, True
            else:
                text = encode_json(found, get_serializer(ENCODERS)).decode()
                failed = False
            return {"content": [{"type": "text", "text": text}], "isError": failed}
        raise RpcError(-32601, f"No method {method!r}")
