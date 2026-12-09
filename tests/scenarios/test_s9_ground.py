"""S9 (D58): ground transport over HTTP. Pune to Agra for 2: trains, buses and cabs are
found, and compare_modes_route puts flight, train, bus and cab in one table with Cheapest,
Fastest door-to-door and Best balance.

Read-only (quotes only) apart from the booking scenario, which uses one throwaway trip and
resets it at the end.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from mcp import Client

pytestmark = pytest.mark.brief
# The brief's date while it is still ahead; later, a date 20 days out.
DAY = max(date(2026, 12, 29), date.today() + timedelta(days=20)).isoformat()
ROUTE = {"origin": "Pune", "destination": "Agra", "date": DAY, "passengers": 2}


async def call(client: Client, tool: str, args: dict) -> dict:
    return (await client.call_tool(tool, args)).structured_content


async def test_pune_agra_trains_buses_and_cabs(mcp_url):
    async with Client(mcp_url) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert {"search_trains", "search_buses", "search_cabs", "compare_modes_route"} <= names
        for tool, args in (("search_trains", ROUTE), ("search_buses", ROUTE),
                           ("search_cabs", {**ROUTE, "kind": "intercity"})):
            out = await call(client, tool, args)
            assert out["ok"] and out["count"] >= 1, (tool, out)
            assert out["source"] == "sample data" and "Sample data" in out["summary"]
            r = out["results"][0]
            assert r["quote_id"].startswith("q_") and "free_cancellation_until" in r
            assert r["refund_if_cancelled_now"]
        trains = await call(client, "search_trains", {**ROUTE, "detail": "full"})
        assert trains["results"][0]["class"] in ("SL", "3AC", "2AC", "1AC")
        assert "berths" in trains["results"][0]["seats"] or "seats" in trains["results"][0]["seats"]
        local = await call(client, "search_cabs", {"city": "Agra", "date": DAY, "passengers": 2,
                                                   "kind": "local_rental", "hours": 4})
        assert local["ok"] and local["count"] >= 1, local
        abroad = await call(client, "search_trains", {**ROUTE, "destination": "London"})
        assert abroad["ok"] and abroad["count"] == 0 and "within one country" in abroad["message"]


async def test_compare_modes_route_pune_agra(mcp_url):
    async with Client(mcp_url) as client:
        out = await call(client, "compare_modes_route", ROUTE)
    assert out["ok"], out
    assert {o["kind"] for o in out["options"]} == {"flight", "train", "bus", "cab"}
    s = out["summary"]
    assert "| Mode | Option | Departs | Arrives | Travel time | Door to door |" in s
    for line in ("Cheapest = ", "Fastest door-to-door = ", "Best balance = "):
        assert line in s, s
    ids = {o["quote_id"] for o in out["options"]}
    assert out["cheapest"]["quote_id"] in ids and out["best_balance"]["quote_id"] in ids
