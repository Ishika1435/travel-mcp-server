"""S5 against the deployed server: break a trip, repair it, verify every receipt (D38)."""

from __future__ import annotations

from live_twostep import book_confirmed
from mcp import Client

DATE = "2027-03-16"


async def call(client: Client, tool: str, args: dict) -> dict:
    result = await client.call_tool(tool, args)
    out = result.structured_content
    assert out is not None, result
    return out


async def flight_and_stay(client: Client) -> tuple[str, str, str]:
    trip = await call(client, "create_trip", {"budget_rupees": 200000, "travellers": 2,
                                              "label": "S5 scenario (throwaway)"})
    trip_id = trip["trip_id"]
    flights = await call(client, "search_flights", {"origin": "Delhi", "destination": "Mumbai",
                                                    "date": DATE, "passengers": 2,
                                                    "sort_by": "departure"})
    early = next(f for f in flights["results"] if int(f["arrives"][13:15]) < 19)
    f = await book_confirmed(client, {"trip_id": trip_id, "quote_id": early["quote_id"]})
    stays = await call(client, "search_stays", {"city": "Mumbai", "check_in": DATE,
                                                "check_out": "2027-03-18", "guests": 2})
    s = await book_confirmed(client, {"trip_id": trip_id,
                                         "quote_id": stays["results"][0]["quote_id"]})
    assert f["ok"] and s["ok"], (f, s)
    return trip_id, f["booking"]["booking_id"], s["booking"]["booking_id"]


async def all_receipts_valid(client: Client, trip_id: str) -> int:
    ledger = await call(client, "get_ledger", {"trip_id": trip_id})
    for r in ledger["receipts"]:
        check = await call(client, "verify_receipt", {"receipt_id": r["receipt_id"]})
        assert check["valid"] is True, check
    return len(ledger["receipts"])


async def test_break_find_repair_verify(mcp_url):
    async with Client(mcp_url) as client:
        trip_id, flight, stay = await flight_and_stay(client)

        broke = await call(client, "break_my_trip", {"trip_id": trip_id, "booking_id": flight,
                                                      "kind": "flight_cancelled"})
        assert broke["ok"] and broke["duplicate"] is False, broke
        assert len(broke["at_risk"]) == 1, broke  # the stay
        assert "Disruption (simulated" in broke["receipt_text"]
        assert broke["receipt_text"].splitlines()[-1].startswith("Check it: verify_receipt(")
        assert broke["page"].endswith(broke["receipt"]["receipt_id"])

        repairs = await call(client, "find_repairs", {"trip_id": trip_id})
        steps = repairs["repairs"]
        assert [s["kind"] for s in steps] == ["flight", "stay"], repairs
        assert steps[0]["status"] == "needs repair" and steps[0]["repairable"] is True
        assert steps[1]["status"] == "waiting"
        opt = next((o for o in steps[0]["options"] if o["when"].count("16 Mar 2027") == 2),
                   steps[0]["options"][0])

        p = await call(client, "preview_change", {"trip_id": trip_id, "booking_id": flight,
                                                  "action": "change",
                                                  "new_quote_id": opt["quote_id"]})
        assert p["ok"] and p["refund_basis"].startswith("provider disruption"), p
        done = await call(client, "change_booking", {"trip_id": trip_id,
                                                     "preview_id": p["preview_id"]})
        assert done["ok"], done
        assert "Refund basis: provider disruption" in done["receipt_text"]
        if opt["when"].count("16 Mar 2027") == 2:
            assert "disruptions_closed" in done, done
            after = await call(client, "get_trip_summary", {"trip_id": trip_id})
            assert after["open_disruptions"] == []
        assert await all_receipts_valid(client, trip_id) == 5
        await call(client, "reset_demo_data", {"trip_id": trip_id})


async def test_short_delay_needs_no_action(mcp_url):
    async with Client(mcp_url) as client:
        trip_id, flight, _ = await flight_and_stay(client)
        broke = await call(client, "break_my_trip", {"trip_id": trip_id, "booking_id": flight,
                                                      "kind": "flight_delayed", "delay_hours": 1})
        assert broke["ok"] and broke["at_risk"] == [], broke
        repairs = await call(client, "find_repairs", {"trip_id": trip_id})
        assert repairs["repairs"] == []
        summary = await call(client, "get_trip_summary", {"trip_id": trip_id})
        assert summary["open_disruptions"][0]["status"] == "no action needed"
        assert await all_receipts_valid(client, trip_id) == 4
        await call(client, "reset_demo_data", {"trip_id": trip_id})


async def test_demo_tool_refuses_other_trips_bookings(mcp_url):
    async with Client(mcp_url) as client:
        trip_a, flight_a, _ = await flight_and_stay(client)
        trip_b, _, _ = await flight_and_stay(client)
        out = await call(client, "break_my_trip", {"trip_id": trip_b, "booking_id": flight_a,
                                                    "kind": "flight_cancelled"})
        assert out["ok"] is False and "has no booking" in out["error"]
        for t in (trip_a, trip_b):
            await call(client, "reset_demo_data", {"trip_id": t})
