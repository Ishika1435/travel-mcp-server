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


async def test_book_a_train_and_a_cab_then_cancel_with_refund_and_receipts(mcp_url):
    """Phase 2: search a train, book it with book_trip (preview, then one yes) together with a
    local cab, see both in get_itinerary and the receipts, cancel the train, and check the
    refund, the ledger and the receipt chain."""
    async with Client(mcp_url) as client:
        trip_id = (await call(client, "create_trip", {
            "budget_rupees": 60000, "travellers": 2, "label": "S9 ground (throwaway)"}))["trip_id"]
        try:
            train = (await call(client, "search_trains", {**ROUTE, "travel_class": "3AC",
                                                          "detail": "full"}))["results"][0]
            cab = (await call(client, "search_cabs", {
                "city": "Agra", "date": DAY, "passengers": 2, "kind": "local_rental",
                "hours": 8}))["results"][0]
            ids = [train["quote_id"], cab["quote_id"]]
            step1 = await call(client, "book_trip", {"trip_id": trip_id, "quote_ids": ids})
            assert step1["ok"] and step1["status"] == "awaiting_confirmation", step1
            assert (await call(client, "get_trip_summary", {"trip_id": trip_id}))["item_count"] == 0
            done = await call(client, "book_trip", {
                "trip_id": trip_id, "quote_ids": step1["quote_ids"],
                "confirmation_ids": step1["confirmation_ids"]})
            assert done["ok"] and done["status"] == "confirmed", done
            booked = {i["kind"]: i for i in done["items"]}
            assert set(booked) == {"train", "cab"}
            assert train["train_no"] in booked["train"]["what"] and "3AC" in booked["train"]["what"]
            assert "car(s)" in booked["cab"]["what"]
            tail = done["summary"].splitlines()[-3:]  # v0.10.1: the Receipts block ends it
            assert tail[0] == "Receipts" and "/receipt/rc_" in tail[1] and "/receipt/rc_" in tail[2]
            assert f"- Train {train['train_no']}: " in done["summary"]

            it = await call(client, "get_itinerary", {"trip_id": trip_id})
            assert it["ok"] and "🚆" in it["summary"] and "🚕" in it["summary"], it
            assert train["train_no"] in it["summary"] and "arrives" in it["summary"]
            rec = await call(client, "get_receipt", {"receipt_id": booked["train"]["receipt_id"]})
            assert rec["valid"] and train["train_no"] in rec["receipt_text"]
            assert "3AC (AC 3-tier)" in rec["receipt_text"]

            pv = await call(client, "preview_change", {
                "trip_id": trip_id, "booking_id": booked["train"]["booking_id"],
                "action": "cancel"})
            assert pv["ok"] and pv["refund"] == train["quoted_price"], pv  # 48+ h ahead
            out = await call(client, "cancel_booking", {"trip_id": trip_id,
                                                        "preview_id": pv["preview_id"]})
            assert out["ok"] and out["refund"] == train["quoted_price"], out
            assert out["summary"].splitlines()[-2] == "Receipts"
            assert out["summary"].splitlines()[-1].startswith(f"- Train {train['train_no']}: ")

            ledger = await call(client, "get_ledger", {"trip_id": trip_id})
            assert ledger["receipt_chain"] == "intact"
            assert [e["type"] for e in ledger["entries"]] == ["charge", "charge", "refund"]
            assert ledger["trip_total"] == cab["quoted_price"]
            for r in ledger["receipts"]:
                v = await call(client, "verify_receipt", {"receipt_id": r["receipt_id"]})
                assert v["ok"] and v["valid"], v
        finally:
            await call(client, "reset_demo_data", {"trip_id": trip_id})
