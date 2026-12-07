"""S8 (D55-D57): the whole-trip journey over HTTP. plan_trip with transfers -> book_trip (one
preview, one yes) -> get_itinerary -> break_my_trip -> find_repairs with a recommended plan ->
cancel_trip (exact refund preview, one yes) -> every receipt verifies -> retries are free.

Safe against any server: one throwaway trip, reset at the end.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from mcp import Client

pytestmark = pytest.mark.brief
DAY = date.today() + timedelta(days=45)


async def call(client: Client, tool: str, args: dict) -> dict:
    return (await client.call_tool(tool, args)).structured_content


async def test_whole_trip_book_repair_cancel(mcp_url):
    async with Client(mcp_url) as client:
        plan = await call(client, "plan_trip", {
            "origin": "Delhi", "destination": "Dubai", "depart": DAY.isoformat(),
            "return_date": (DAY + timedelta(days=3)).isoformat(), "travellers": 2,
            "budget_rupees": 400000})
        assert plan["ok"] and plan["packages"], plan
        assert "Airport → hotel" in plan["summary"]
        pkg = plan["packages"][0]
        assert pkg["quote_ids"] and "≈ US$" in pkg["indicative"]

        trip_id = (await call(client, "create_trip", {
            "budget_rupees": 400000, "travellers": 2, "label": "S8 (throwaway)"}))["trip_id"]
        try:
            step1 = await call(client, "book_trip", {"trip_id": trip_id,
                                                     "quote_ids": pkg["quote_ids"]})
            assert step1["ok"] and step1["status"] == "awaiting_confirmation", step1
            assert "one yes books all" in step1["summary"]
            summ = await call(client, "get_trip_summary", {"trip_id": trip_id})
            assert summ["item_count"] == 0  # step 1 booked nothing

            done = await call(client, "book_trip", {
                "trip_id": trip_id, "quote_ids": step1["quote_ids"],
                "confirmation_ids": step1["confirmation_ids"]})
            assert done["ok"] and done["status"] == "confirmed", done
            n = len(step1["quote_ids"])
            assert len(done["items"]) == n and done["trip_total"] == step1["trip_total_after"]
            again = await call(client, "book_trip", {
                "trip_id": trip_id, "quote_ids": step1["quote_ids"],
                "confirmation_ids": step1["confirmation_ids"]})
            assert again["duplicate"] is True and again["trip_total"] == done["trip_total"]

            it = await call(client, "get_itinerary", {"trip_id": trip_id})
            assert it["ok"] and it["days"] and "UTC+4" in it["summary"]  # Dubai local time

            flight = next(i for i in done["items"] if i["kind"] == "flight")
            broke = await call(client, "break_my_trip", {
                "trip_id": trip_id, "booking_id": flight["booking_id"],
                "kind": "flight_cancelled"})
            assert broke["ok"], broke
            rep = await call(client, "find_repairs", {"trip_id": trip_id})
            assert rep["ok"] and rep.get("recommended_plan"), rep
            assert "Recommended" in rep["summary"]

            c1 = await call(client, "cancel_trip", {"trip_id": trip_id})
            assert c1["ok"] and c1["status"] == "preview", c1
            c2 = await call(client, "cancel_trip", {"trip_id": trip_id,
                                                    "preview_ids": c1["preview_ids"]})
            assert c2["ok"] and c2["total_refund"] == c1["total_refund"], c2
            c3 = await call(client, "cancel_trip", {"trip_id": trip_id,
                                                    "preview_ids": c1["preview_ids"]})
            assert c3["duplicate"] is True

            for item in done["items"] + c2["items"]:
                v = await call(client, "verify_receipt", {"receipt_id": item["receipt_id"]})
                assert v["ok"] and v["valid"], v
            ledger = await call(client, "get_ledger", {"trip_id": trip_id})
            assert ledger["ok"]
        finally:
            await call(client, "reset_demo_data", {"trip_id": trip_id})
