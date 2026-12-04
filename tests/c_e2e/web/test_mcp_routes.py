"""The MCP server: JSON-RPC over HTTP, with the API's bearer token."""

from __future__ import annotations

import json

import pytest
from litestar.testing import AsyncTestClient

from passerby.accounts.models import User
from tests.c_e2e.conftest import add_visit, api_token, make_project

pytestmark = pytest.mark.anyio


def rpc(method: str, params: dict | None = None, id_: int = 1) -> dict:
    return {"jsonrpc": "2.0", "id": id_, "method": method, "params": params or {}}


async def test_a_session(litestar_app, db_session, owner) -> None:
    """Initialize, list the tools, call them; the user's projects alone."""
    project = make_project(db_session, owner, "example.com", name="Lab")
    add_visit(db_session, project, "example.com", "/pricing")
    stranger = User.new("stranger@example.com", "stranger")
    db_session.add(stranger)
    db_session.commit()
    token = api_token(db_session, owner)
    bearer = {"Authorization": f"Bearer {token}"}

    async with AsyncTestClient(app=litestar_app) as client:

        async def call(method: str, params: dict | None = None) -> dict:
            response = await client.post(
                "/mcp/", json=rpc(method, params), headers=bearer
            )
            assert response.status_code == 200
            return response.json()

        anonymous = await client.post("/mcp/", json=rpc("ping"))
        init = await call("initialize", {"protocolVersion": "2025-03-26"})
        noticed = await client.post(
            "/mcp/",
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            headers=bearer,
        )
        tools = await call("tools/list")
        projects = await call("tools/call", {"name": "list_projects"})
        table = await call(
            "tools/call",
            {
                "name": "get_table",
                "arguments": {"project_id": str(project.id), "table": "pages"},
            },
        )
        stats = await call(
            "tools/call",
            {"name": "get_stats", "arguments": {"project_id": str(project.id)}},
        )
        unknown = await call(
            "tools/call",
            {"name": "get_stats", "arguments": {"project_id": str(stranger.id)}},
        )
        missing = await call("resources/list")

    assert anonymous.status_code == 401
    assert init["result"]["protocolVersion"] == "2025-03-26"
    assert noticed.status_code == 202
    assert {t["name"] for t in tools["result"]["tools"]} == {
        "list_projects",
        "get_stats",
        "get_table",
    }
    [listed] = json.loads(projects["result"]["content"][0]["text"])
    assert (listed["name"], listed["last_30_days"]["visits"]) == ("Lab", 1)
    rows = json.loads(table["result"]["content"][0]["text"])["rows"]
    assert rows[0]["value"] == "/pricing"
    assert not stats["result"]["isError"]
    assert unknown["result"]["isError"]
    assert "not found" in unknown["result"]["content"][0]["text"]
    assert missing["error"]["code"] == -32601
