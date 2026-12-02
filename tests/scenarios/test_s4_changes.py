"""S4 against the deployed server, on fresh throwaway trips that reset themselves (D15)."""

from __future__ import annotations

from live_twostep import book_confirmed
from mcp import Client

DATE = "2027-03-16"


async def call(client: Client, tool: str, args: dict) -> dict:
    result = await client.call_tool(tool, args)
    out = result.structured_content
    assert out is not None, result
    return out


async def new_trip(client: Client) -> str:
    out = await call(client, "create_trip", {"budget_rupees": 150000, "travellers": 2,
                                             "label": "S4 scenario (throwaway)"})
    return out["trip_id"]


async def flight_options(client: Client) -> list[dict]:
    out = await call(client, "search_flights", {"origin": "Bengaluru", "destination": "Kochi",
                                                "date": DATE, "passengers": 2})
    assert out["count"] >= 2, out
    return out["results"]


async def book(client: Client, trip_id: str, quote_id: str) -> dict:
    out = await book_confirmed(client, {"trip_id": trip_id, "quote_id": quote_id})
    assert out["ok"], out
    return out


async def test_book_reply_tells_assistant_about_the_receipt(mcp_url):
    async with Client(mcp_url) as client:
        trip_id = await new_trip(client)
        out = await book(client, trip_id, (await flight_options(client))[0]["quote_id"])
        rid = out["receipt"]["receipt_id"]
        assert out["receipt_line"].startswith(f"Receipt {rid} (receipt #2 in this trip's chain)")
        assert f"receipt_id {rid}" in out["next_step"] and "verify_receipt" in out["next_step"]
        await call(client, "reset_demo_data", {"trip_id": trip_id})


async def test_preview_then_cancel_once(mcp_url):
    async with Client(mcp_url) as client:
        trip_id = await new_trip(client)
        opts = await flight_options(client)
        booked = await book(client, trip_id, opts[0]["quote_id"])
        bk = booked["booking"]["booking_id"]

        refused = await call(client, "cancel_booking", {"trip_id": trip_id})
        assert refused["ok"] is False and "Run preview_change first" in refused["error"]

        p = await call(client, "preview_change", {"trip_id": trip_id, "booking_id": bk,
                                                  "action": "cancel"})
        assert p["ok"] and p["refund"] == opts[0]["quoted_price"]  # 48h+ away: full refund
        assert p["changed"] == "Nothing yet: this is a preview."
        summary = await call(client, "get_trip_summary", {"trip_id": trip_id})
        assert summary["item_count"] == 1  # the preview changed nothing

        done = await call(client, "cancel_booking", {"trip_id": trip_id,
                                                     "preview_id": p["preview_id"]})
        assert done["ok"] and done["duplicate"] is False and done["trip_total"] == "₹0"
        again = await call(client, "cancel_booking", {"trip_id": trip_id,
                                                      "preview_id": p["preview_id"]})
        assert again["duplicate"] is True
        assert again["receipt"]["receipt_id"] == done["receipt"]["receipt_id"]
        check = await call(client, "verify_receipt",
                           {"receipt_id": done["receipt"]["receipt_id"]})
        assert check["valid"] is True
        await call(client, "reset_demo_data", {"trip_id": trip_id})


async def test_change_flight(mcp_url):
    async with Client(mcp_url) as client:
        trip_id = await new_trip(client)
        opts = await flight_options(client)
        booked = await book(client, trip_id, opts[0]["quote_id"])
        fresh = await flight_options(client)
        target = next(o for o in fresh if o["flight"] != opts[0]["flight"])
        p = await call(client, "preview_change", {
            "trip_id": trip_id, "booking_id": booked["booking"]["booking_id"],
            "action": "change", "new_quote_id": target["quote_id"]})
        assert p["ok"] and p["new_charge"] == target["quoted_price"], p
        done = await call(client, "change_booking", {"trip_id": trip_id,
                                                     "preview_id": p["preview_id"]})
        assert done["ok"] and done["message"].startswith("Changed"), done
        assert done["trip_total"] == target["quoted_price"]
        ledger = await call(client, "get_ledger", {"trip_id": trip_id})
        assert sorted(e["type"] for e in ledger["entries"]) == ["charge", "charge", "refund"]
        assert ledger["receipt_chain"] == "intact"
        await call(client, "reset_demo_data", {"trip_id": trip_id})


async def test_stale_preview_and_dependents(mcp_url):
    async with Client(mcp_url) as client:
        trip_id = await new_trip(client)
        flight = await book(client, trip_id, (await flight_options(client))[0]["quote_id"])
        p = await call(client, "preview_change", {
            "trip_id": trip_id, "booking_id": flight["booking"]["booking_id"], "action": "cancel"})
        stay = await call(client, "search_stays", {"city": "Kochi", "check_in": DATE,
                                                   "check_out": "2027-03-18", "guests": 2})
        await book(client, trip_id, stay["results"][0]["quote_id"])
        stale = await call(client, "cancel_booking", {"trip_id": trip_id,
                                                      "preview_id": p["preview_id"]})
        assert stale["ok"] is False and "out of date" in stale["error"]
        p2 = await call(client, "preview_change", {
            "trip_id": trip_id, "booking_id": flight["booking"]["booking_id"], "action": "cancel"})
        assert "depend on this booking" in p2["dependents_warning"]
        await call(client, "reset_demo_data", {"trip_id": trip_id})


async def test_reset_one_trip_only(mcp_url):
    async with Client(mcp_url) as client:
        keep = await new_trip(client)
        wipe = await new_trip(client)
        opts = await flight_options(client)
        await book(client, keep, opts[0]["quote_id"])
        await book(client, wipe, opts[1]["quote_id"])

        refused = await call(client, "reset_demo_data", {"trip_id": "all"})
        assert refused["ok"] is False and "only resets one trip" in refused["error"]

        out = await call(client, "reset_demo_data", {"trip_id": wipe})
        assert out["ok"] and "No other trip was touched" in out["message"]
        after = await call(client, "get_trip_summary", {"trip_id": wipe})
        assert after["item_count"] == 0 and after["receipts"] == 1
        kept = await call(client, "get_trip_summary", {"trip_id": keep})
        assert kept["item_count"] == 1 and kept["receipt_chain"] == "intact"
        await call(client, "reset_demo_data", {"trip_id": keep})


async def test_readable_receipt_page_and_reset_record(mcp_url):
    """D30 and the D28 addendum on the live server."""
    import httpx

    async with Client(mcp_url) as client:
        trip_id = await new_trip(client)
        booked = await book(client, trip_id, (await flight_options(client))[0]["quote_id"])
        rid = booked["receipt"]["receipt_id"]
        assert f"Receipt #2 in this trip's chain: {rid}" in booked["receipt_text"]

        got = await call(client, "get_receipt", {"receipt_id": rid})
        assert got["ok"] and got["valid"] is True
        assert got["receipt_text"].startswith("RECEIPT - Receipts, Not Promises")
        page = httpx.get(got["page"], timeout=30)
        assert page.status_code == 200 and f"Receipt #2 in this trip's chain: {rid}" in page.text

        out = await call(client, "reset_demo_data", {"trip_id": trip_id})
        assert out["previous_chain"]["receipts"] == 2
        assert out["previous_chain"]["last_hash"] == booked["receipt"]["hash"]
        assert "Demo reset" in out["receipt_text"]
