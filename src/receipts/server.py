"""MCP server entry point. Tools stay thin; domain logic lives in receipts.domain."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from mcp.server.mcpserver import MCPServer
from starlette.requests import Request
from starlette.responses import JSONResponse

from receipts import __version__
from receipts.errors import safe_tool

logging.basicConfig(level=logging.INFO)

IST = ZoneInfo("Asia/Kolkata")

INSTRUCTIONS = """\
Receipts, Not Promises: plan, book, change and cancel a trip within India.
All inventory is sample data (synthetic flights, stays and activities), prices in rupees,
times in IST. Every write returns a receipt read back from the database.
No login is needed. Call ping to check the server is up."""

mcp = MCPServer(
    name="receipts-not-promises",
    title="Receipts, Not Promises",
    instructions=INSTRUCTIONS,
    version=__version__,
)


@mcp.tool(
    description=(
        "Check that the travel server is up. Takes no input. Returns the server version and the "
        "current time in IST. Use it first if you are unsure the connection works."
    )
)
@safe_tool
def ping() -> dict[str, Any]:
    now = datetime.now(IST)
    return {
        "ok": True,
        "message": "Receipts, Not Promises is up.",
        "version": __version__,
        "server_time_ist": now.strftime("%d %b %Y, %H:%M IST"),
    }


@mcp.custom_route("/health", methods=["GET"])
async def health(_: Request) -> JSONResponse:
    # Cheap keep-alive target (D1): no database access.
    return JSONResponse({"status": "ok", "version": __version__})


# host="0.0.0.0" keeps the SDK from enabling localhost-only Host checks: this is a
# public, no-auth endpoint (D6, D11).
app = mcp.streamable_http_app(
    streamable_http_path="/mcp",
    stateless_http=True,
    json_response=True,
    host="0.0.0.0",
)
