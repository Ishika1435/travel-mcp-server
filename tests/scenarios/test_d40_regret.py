"""D40 against the deployed server: terms before booking, the two-step book_item, and a
cancellation inside the 60-minute regret window. Uses tomorrow's flight, so it is inside 48
hours and the regret window is what makes the refund full. The trip resets itself."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from mcp import Client

IST = timezone(timedelta(hours=5, minutes=30))


async def call(client: Client, tool: str, args: dict) -> dict:
    result = await client.call_tool(tool, args)
    out = result.structured_content
    assert out is not None, result
    return out


async def test_confirm_book_and_regret_cancel(mcp_url):
    tomorrow = (datetime.now(IST) + timedelta(days=1)).date().isoformat()
    async with Client(mcp_url) as client:
        trip = await call(client, "create_trip", {"budget_rupees": 100000, "travellers": 1,
                                                  "label": "D40 scenario (throwaway)"})
        trip_id = trip["trip_id"]
        found = await call(client, "search_flights", {"origin": "Delhi", "destination": "Mumbai",
                                                      "date": tomorrow, "passengers": 1})
        assert found["ok"] and found["count"] >= 1, found
        option = found["results"][0]
        assert option["refund_if_cancelled_now"].endswith("(100%)")
        assert option["free_cancellation_until"]
        assert "regret window" in found["cancellation_note"]

        stays = await call(client, "search_stays", {
            "city": "Mumbai", "check_in": tomorrow, "guests": 1,
            "check_out": (datetime.now(IST) + timedelta(days=2)).date().isoformat()})
        stay = stays["results"][0]
        assert stay["refund_if_cancelled_now"].endswith("(100%)")

        # Step 1 books nothing, for the flight and the hotel together.
        args = {"trip_id": trip_id, "quote_id": option["quote_id"]}
        first = await call(client, "book_item", args)
        stay_args = {"trip_id": trip_id, "quote_id": stay["quote_id"]}
        stay_first = await call(client, "book_item", stay_args)
        assert stay_first["status"] == "awaiting_confirmation", stay_first
        assert first["ok"] and first["status"] == "awaiting_confirmation", first
        assert first["needs_confirmation"] is True and first["booked"] is False
        terms = first["cancellation"]
        assert terms["starts_within_48_hours"] is True
        assert terms["basis"].startswith("regret window")
        assert first["details"]["price"] == option["quoted_price"]
        summary = await call(client, "get_trip_summary", {"trip_id": trip_id})
        assert summary["item_count"] == 0 and summary["version"] == 1

        # Step 2, after the user's yes.
        booked = await call(client, "book_item", {**args,
                                                  "confirmation_id": first["confirmation_id"]})
        assert booked["ok"] and booked["duplicate"] is False, booked
        assert booked["confirmation"]["confirmed"] is True
        assert booked["cancellation"]["basis"].startswith("regret window")
        assert "Confirmed: details and terms returned at" in booked["receipt_text"]
        assert "Free cancellation until:" in booked["receipt_text"]
        again = await call(client, "book_item", {**args,
                                                 "confirmation_id": first["confirmation_id"]})
        assert again["duplicate"] is True
        assert again["receipt"]["receipt_id"] == booked["receipt"]["receipt_id"]

        # The hotel's confirmation is still valid after the flight was booked.
        stay_booked = await call(client, "book_item", {
            **stay_args, "confirmation_id": stay_first["confirmation_id"]})
        assert stay_booked["ok"] and stay_booked["duplicate"] is False, stay_booked
        # D53: the user's own flight booking is not a surprise: a note, not a warning.
        assert "since_confirmation" not in stay_booked
        assert "includes the other bookings" in stay_booked["trip_total_note"]

        summary = await call(client, "get_trip_summary", {"trip_id": trip_id})
        assert summary["item_count"] == 2
        item = next(i for i in summary["items"] if i["kind"] == "flight")
        assert item["cancellation"]["basis"].startswith("If cancelled now:")
        assert item["cancellation"]["refund_if_cancelled_now"].endswith("(100%)")
        assert "3 of 3 regret-window refunds left" in item["cancellation"]["regret_window"]

        # Cancel inside the window: full refund, and the receipt says why.
        booking_id = booked["booking"]["booking_id"]
        p = await call(client, "preview_change", {"trip_id": trip_id, "booking_id": booking_id,
                                                  "action": "cancel"})
        assert p["ok"] and "regret window" in p["refund_basis"], p
        assert p["refund"] == option["quoted_price"]
        done = await call(client, "cancel_booking", {"trip_id": trip_id,
                                                     "preview_id": p["preview_id"]})
        assert done["ok"], done
        assert "within the 60-minute regret window" in done["receipt_text"]

        ledger = await call(client, "get_ledger", {"trip_id": trip_id})
        assert len(ledger["receipts"]) == 4
        for r in ledger["receipts"]:
            check = await call(client, "verify_receipt", {"receipt_id": r["receipt_id"]})
            assert check["valid"] is True, check
        assert ledger["trip_total"] == stay["quoted_price"]
        await call(client, "reset_demo_data", {"trip_id": trip_id})
