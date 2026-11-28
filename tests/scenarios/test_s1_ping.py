"""S1: the server answers over Streamable HTTP with no auth."""

import httpx
from mcp import Client


async def test_lists_and_calls_ping(mcp_url: str):
    async with Client(mcp_url) as client:
        tools = await client.list_tools()
        assert "ping" in [t.name for t in tools.tools]
        result = await client.call_tool("ping", {})
        assert not result.is_error
        assert result.structured_content["ok"] is True
        assert "IST" in result.structured_content["server_time_ist"]


async def test_health_needs_no_auth(mcp_url: str):
    base = mcp_url.rsplit("/mcp", 1)[0]
    r = httpx.get(f"{base}/health", timeout=10)
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
