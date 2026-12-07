"""D50: the default replies are brief, keep everything a customer acts on, and stay
verifiable; detail='full' still returns every audit field."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest
from mcp import Client

pytestmark = pytest.mark.brief
DAY = date(2027, 3, 9)


async def call(client: Client, tool: str, args: dict) -> tuple[dict, int]:
    result = await client.call_tool(tool, args)
    text = "".join(getattr(c, "text", "") for c in result.content)
    assert json.loads(text) == result.structured_content  # compact text, same data
    assert "\n  " not in text  # not indented
    return result.structured_content, len(text.encode())


async def test_brief_plan_book_and_verify(mcp_url):
    async with Client(mcp_url) as client:
        trip, _ = await call(client, "create_trip", {"budget_rupees": 60000, "travellers": 1,
                                                     "label": "brief scenario (throwaway)"})
        assert trip["ok"] and trip["trip_id"] in trip["summary"]
        assert "receipt_text" not in trip and trip["receipt"]["page"].endswith(
            trip["receipt"]["receipt_id"])
        trip_id = trip["trip_id"]
        try:
            for k in range(20):
                found, brief_bytes = await call(client, "search_flights", {
                    "origin": "Delhi", "destination": "Mumbai",
                    "date": (DAY + timedelta(days=k)).isoformat()})
                if found["count"]:
                    break
            assert 1 <= found["count"] <= 5
            assert found["summary"].count("\n| ") == found["count"] + 1  # header + one row each
            row = found["results"][0]
            assert {"quote_id", "flight", "departs", "quoted_price",
                    "free_cancellation_until"} <= set(row)
            assert "quoted_price_inr" not in row and "cancellation_note" not in found

            step1, _ = await call(client, "book_item", {"trip_id": trip_id,
                                                        "quote_id": row["quote_id"]})
            assert step1["status"] == "awaiting_confirmation" and step1["booked"] is False
            assert "Not booked yet" in step1["summary"]
            assert step1["confirmation_id"] in step1["next_step"]
            assert "free_cancellation_until" in step1["cancellation"]

            booked, booked_bytes = await call(client, "book_item", {
                "trip_id": trip_id, "quote_id": row["quote_id"],
                "confirmation_id": step1["confirmation_id"]})
            assert booked["ok"] and booked["status"] == "confirmed"
            r = booked["receipt"]
            assert r["page"].endswith(r["receipt_id"]) and "hash checked" in r["verified"]
            assert booked["booking"]["booking_id"] in booked["summary"]
            assert r["receipt_id"] in booked["summary"] and "Booked" in booked["summary"]
            assert "receipt_text" not in booked and "next_step" in booked

            full, full_bytes = await call(client, "get_trip_summary",
                                          {"trip_id": trip_id, "detail": "full"})
            short, short_bytes = await call(client, "get_trip_summary", {"trip_id": trip_id})
            assert short["trip_total"] == full["trip_total"] == booked["trip_total"]
            assert short_bytes < full_bytes

            check, _ = await call(client, "verify_receipt", {"receipt_id": r["receipt_id"]})
            assert check["valid"] is True
        finally:
            await client.call_tool("reset_demo_data", {"trip_id": trip_id})
