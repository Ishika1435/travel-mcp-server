"""Batch 4 (D46) over MCP: compare_options and split_costs on a throwaway trip that resets
itself. Both tools only read."""

from __future__ import annotations

from live_twostep import book_confirmed
from mcp import Client

DATE = "2027-03-18"


async def call(client: Client, tool: str, args: dict) -> dict:
    out = (await client.call_tool(tool, args)).structured_content
    assert out is not None
    return out


async def test_compare_options_explains_the_pick(mcp_url):
    async with Client(mcp_url) as client:
        trip = await call(client, "create_trip", {"budget_rupees": 60000, "travellers": 1,
                                                  "label": "compare_options (throwaway)"})
        trip_id = trip["trip_id"]
        try:
            found = await call(client, "search_flights", {"origin": "Delhi", "destination":
                                                          "Mumbai", "date": DATE})
            assert found["count"] >= 2, found
            ids = [r["quote_id"] for r in found["results"][:3]]
            out = await call(client, "compare_options", {"trip_id": trip_id, "quote_ids": ids})
            assert out["ok"], out
            assert len(out["ranked"]) == len(ids) and out["ranked"][0]["rank"] == 1
            assert out["explanation"].endswith(out["runner_up_wins_if"])
            assert " is the best pick: " in out["explanation"]
            assert out["changed"].startswith("Nothing")
            again = await call(client, "compare_options", {"trip_id": trip_id, "quote_ids": ids})
            assert [r["quote_id"] for r in again["ranked"]] == [r["quote_id"]
                                                                for r in out["ranked"]]
            bad = await call(client, "compare_options", {"trip_id": trip_id,
                                                         "quote_ids": ids[:1]})
            assert bad["ok"] is False and "2 to 5" in bad["error"]
            ledger = await call(client, "get_ledger", {"trip_id": trip_id})
            assert ledger["entries"] == []          # nothing booked or charged
        finally:
            await call(client, "reset_demo_data", {"trip_id": trip_id})


async def test_split_costs_adds_up_to_the_ledger(mcp_url):
    async with Client(mcp_url) as client:
        trip = await call(client, "create_trip", {"budget_rupees": 60000, "travellers": 1,
                                                  "label": "split_costs (throwaway)"})
        trip_id = trip["trip_id"]
        try:
            found = await call(client, "search_flights", {"origin": "Delhi", "destination":
                                                          "Mumbai", "date": DATE})
            booked = await book_confirmed(client, {"trip_id": trip_id,
                                                   "quote_id": found["results"][0]["quote_id"]})
            assert booked["ok"], booked
            out = await call(client, "split_costs", {"trip_id": trip_id,
                                                     "people": ["Asha", "Ravi", "Meera"]})
            assert out["ok"], out
            ledger = await call(client, "get_ledger", {"trip_id": trip_id})
            net = sum(e["amount_inr"] * (1 if e["type"] == "charge" else -1)
                      for e in ledger["entries"])
            assert sum(p["share_inr"] for p in out["people"]) == net
            assert out["net_spend"] == ledger["trip_total"]
            bad = await call(client, "split_costs", {"trip_id": trip_id, "people": 1})
            assert bad["ok"] is False and "2 to 9" in bad["error"]
        finally:
            await call(client, "reset_demo_data", {"trip_id": trip_id})
