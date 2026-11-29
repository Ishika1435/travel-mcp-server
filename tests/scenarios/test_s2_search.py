"""S2 against the deployed server: search tools, quotes, plain errors, 2-second budget.

Searches only create quote rows, which expire on their own, so these runs leave no
trip data behind (D15).
"""

from __future__ import annotations

import time

import pytest
from mcp import Client

BUDGET_MS = 2000


async def call(client: Client, tool: str, args: dict) -> dict:
    t = time.perf_counter()
    result = await client.call_tool(tool, args)
    client_ms = int((time.perf_counter() - t) * 1000)
    out = result.structured_content
    assert out is not None, result
    print(f"{tool}: server {out.get('server_ms')} ms, round trip {client_ms} ms, "
          f"ok={out['ok']} count={out.get('count')}")
    return out


async def test_tools_are_listed(mcp_url):
    async with Client(mcp_url) as client:
        names = {t.name for t in (await client.list_tools()).tools}
    assert {"search_flights", "search_stays", "search_activities"} <= names


async def test_search_flights(mcp_url):
    async with Client(mcp_url) as client:
        out = await call(client, "search_flights", {
            "origin": "Bombay", "destination": "Goa", "date": "2027-01-15", "passengers": 2})
    assert out["ok"] and out["count"] >= 1 and out["source"] == "sample data"
    r = out["results"][0]
    assert r["quote_id"].startswith("q_") and r["quote_expires_at"].endswith("IST")
    assert r["quoted_price"].startswith("₹")
    assert out["server_ms"] < BUDGET_MS


async def test_search_stays(mcp_url):
    async with Client(mcp_url) as client:
        out = await call(client, "search_stays", {
            "city": "Goa", "check_in": "2026-12-28", "check_out": "2027-01-02", "guests": 3})
    assert out["ok"] and out["count"] >= 1
    assert out["results"][0]["nights"] == 5 and out["results"][0]["rooms"] == 2
    assert out["server_ms"] < BUDGET_MS


async def test_search_activities(mcp_url):
    async with Client(mcp_url) as client:
        out = await call(client, "search_activities", {
            "city": "Varanasi", "date": "2027-03-21", "participants": 2})
    assert out["ok"] and out["count"] >= 1
    assert out["server_ms"] < BUDGET_MS


async def test_no_direct_route_is_an_answer_not_an_error(mcp_url):
    async with Client(mcp_url) as client:
        out = await call(client, "search_flights", {
            "origin": "Kochi", "destination": "Varanasi", "date": "2027-02-02"})
    assert out["ok"] and out["count"] == 0 and len(out["alternatives"]) == 2


@pytest.mark.parametrize("tool,args,needle", [
    ("search_flights", {"origin": "Atlantis", "destination": "Goa", "date": "2027-01-15"},
     "Atlantis"),
    ("search_flights", {"origin": "Delhi", "destination": "Goa", "date": "2026-01-15"},
     "in the past"),
    ("search_flights", {"origin": "Delhi", "destination": "Goa", "date": "15/01/2027"},
     "YYYY-MM-DD"),
    ("search_stays", {"city": "Goa", "check_in": "2027-01-10", "check_out": "2027-01-08"},
     "must be after"),
    ("search_activities", {"city": "Jaipur", "date": "2027-09-01"}, "outside the sample data"),
])
async def test_plain_errors(mcp_url, tool, args, needle):
    async with Client(mcp_url) as client:
        out = await call(client, tool, args)
    assert out["ok"] is False
    assert needle in out["error"]
    assert len(out["alternatives"]) == 2
    assert "Traceback" not in out["error"] and "File \"" not in out["error"]
