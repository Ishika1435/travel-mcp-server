"""v0.6.4 against the deployed server: book_item step 1 warns in plain words when the item
starts within 48 hours, and says nothing extra when it doesn't. Books nothing; the trip resets
itself. (Late arrivals and the wording of refund reasons need a controlled clock: unit tests.)"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from mcp import Client

IST = timezone(timedelta(hours=5, minutes=30))


async def call(client: Client, tool: str, args: dict) -> dict:
    out = (await client.call_tool(tool, args)).structured_content
    assert out is not None
    return out


async def test_step_one_warns_inside_48_hours(mcp_url):
    tomorrow = (datetime.now(IST) + timedelta(days=1)).date().isoformat()
    async with Client(mcp_url) as client:
        trip = await call(client, "create_trip", {"budget_rupees": 100000, "travellers": 1,
                                                  "label": "v0.6.4 warning (throwaway)"})
        trip_id = trip["trip_id"]
        try:
            near = await call(client, "search_flights", {"origin": "Delhi",
                                                         "destination": "Mumbai",
                                                         "date": tomorrow, "passengers": 1})
            first = await call(client, "book_item", {"trip_id": trip_id,
                                                     "quote_id": near["results"][-1]["quote_id"]})
            assert first["status"] == "awaiting_confirmation", first
            assert first["cancellation"]["starts_within_48_hours"] is True
            assert "after the first 60 minutes, cancelling refunds only ₹" in first["warning"]
            assert "(50%)" in first["warning"]
            assert first["next_step"].startswith("Say the warning to the user first")

            far = await call(client, "search_flights", {"origin": "Delhi",
                                                        "destination": "Mumbai",
                                                        "date": "2027-03-10", "passengers": 1})
            later = await call(client, "book_item", {"trip_id": trip_id,
                                                     "quote_id": far["results"][0]["quote_id"]})
            assert later["status"] == "awaiting_confirmation" and "warning" not in later
        finally:
            await call(client, "reset_demo_data", {"trip_id": trip_id})
