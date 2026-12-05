"""Batch 5 (D47) over MCP: Delhi to Mumbai on 15 Mar 2027, IJ319 (lands 00:35) against DS317.
A late arrival is not the best pick under 'balanced' when DS317 costs at most 30% more; under
'cheapest' IJ319 stays first with the warning in the first sentence. Read-only; the throwaway
trip resets itself."""

from __future__ import annotations

from mcp import Client

DATE = "2027-03-15"


async def call(client: Client, tool: str, args: dict) -> dict:
    out = (await client.call_tool(tool, args)).structured_content
    assert out is not None
    return out


async def test_late_arrival_is_not_the_best_pick_15_mar(mcp_url):
    async with Client(mcp_url) as client:
        trip = await call(client, "create_trip", {"budget_rupees": 60000, "travellers": 1,
                                                  "label": "compare late arrival (throwaway)"})
        trip_id = trip["trip_id"]
        try:
            found = await call(client, "search_flights", {"origin": "Delhi", "destination":
                                                          "Mumbai", "date": DATE, "limit": 20})
            ij = next(r for r in found["results"] if r["flight"].endswith("IJ319"))
            ds = next(r for r in found["results"] if r["flight"].endswith("DS317"))
            gap = ds["quoted_price_inr"] - ij["quoted_price_inr"]
            ids = [ij["quote_id"], ds["quote_id"]]

            out = await call(client, "compare_options", {"trip_id": trip_id, "quote_ids": ids,
                                                         "priority": "balanced"})
            assert out["ok"], out
            assert out["best"]["quote_id"] == ds["quote_id"], out["explanation"]
            assert f"is ₹{gap:,} cheaper but lands at 00:35 and needs a late check-in" \
                in out["explanation"]
            assert "rating" not in out["runner_up_wins_if"]
            assert "\n" not in out["explanation"]

            cheap = await call(client, "compare_options", {"trip_id": trip_id,
                                                           "quote_ids": ids,
                                                           "priority": "cheapest"})
            assert cheap["best"]["quote_id"] == ij["quote_id"]
            assert "needs a late check-in" in cheap["explanation"].split(". ")[0]
            print("\nbalanced:", out["explanation"], "\ncheapest:", cheap["explanation"])
        finally:
            await call(client, "reset_demo_data", {"trip_id": trip_id})
