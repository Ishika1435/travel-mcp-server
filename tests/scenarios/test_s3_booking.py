"""S3 against the deployed server, always on fresh throwaway trips (D15).

Each run books a couple of plentiful seats in March 2027. It deliberately does not try
to exhaust scarce inventory on the shared server; sold-out and races are covered by
tests/unit/test_concurrency.py on CI Postgres.
"""

from __future__ import annotations

import re
from datetime import date, timedelta

from live_twostep import book_confirmed
from mcp import Client

DATE = "2027-03-09"
FALLBACK_DAYS = 20  # the shared server's seats on DATE can run out; try the next days


async def call(client: Client, tool: str, args: dict) -> dict:
    result = await client.call_tool(tool, args)
    out = result.structured_content
    assert out is not None, result
    return out


async def new_trip(client: Client, budget: int = 60000) -> str:
    out = await call(client, "create_trip", {"budget_rupees": budget, "travellers": 2,
                                             "label": "scenario test (throwaway)"})
    assert out["ok"], out
    return out["trip_id"]


def seats(option: dict) -> int:
    return int(re.search(r"\d+", option["seats"]).group())


async def search(client: Client, day: str) -> dict:
    out = await call(client, "search_flights", {"origin": "Delhi", "destination": "Jaipur",
                                                "date": day, "passengers": 2})
    assert out["ok"], out
    return out


async def first_flight(client: Client, min_seats: int = 2) -> dict:
    """The first Delhi to Jaipur flight with at least min_seats seats, on DATE or, if other
    trips have used them up on the shared server, the next date that has them."""
    start = date.fromisoformat(DATE)
    for k in range(FALLBACK_DAYS):
        day = (start + timedelta(days=k)).isoformat()
        out = await search(client, day)
        ok = [r for r in out["results"] if seats(r) >= min_seats]
        if ok:
            assert "book_item" in out["next_step"]
            return {**ok[0], "_date": day}
    raise AssertionError(f"No Delhi to Jaipur flight with {min_seats} seats from {DATE} "
                         f"for {FALLBACK_DAYS} days")


async def test_plan_book_audit(mcp_url):
    async with Client(mcp_url) as client:
        trip_id = await new_trip(client)
        option = await first_flight(client)

        booked = await book_confirmed(client, {"trip_id": trip_id, "quote_id": option["quote_id"]})
        assert booked["ok"] and booked["duplicate"] is False, booked
        assert booked["booking"]["price"] == option["quoted_price"]
        assert "hash verified" in booked["receipt"]["read_back"]
        assert list(booked)[-3:] == ["changed", "trip_total", "remaining_budget"]
        receipt_id = booked["receipt"]["receipt_id"]

        again = await call(client, "book_item", {"trip_id": trip_id, "quote_id": option["quote_id"]})
        assert again["ok"] and again["duplicate"] is True
        assert again["receipt"]["receipt_id"] == receipt_id

        summary = await call(client, "get_trip_summary", {"trip_id": trip_id})
        assert summary["item_count"] == 1 and summary["receipt_chain"] == "intact"
        assert summary["trip_total"] == option["quoted_price"]

        ledger = await call(client, "get_ledger", {"trip_id": trip_id})
        assert [r["seq"] for r in ledger["receipts"]] == [1, 2]
        assert len(ledger["entries"]) == 1

        check = await call(client, "verify_receipt", {"receipt_id": receipt_id})
        assert check["ok"] and check["valid"] is True, check
        first = await call(client, "verify_receipt",
                           {"receipt_id": ledger["receipts"][0]["receipt_id"]})
        assert first["valid"] is True


async def test_already_booked_with_a_new_quote(mcp_url):
    async with Client(mcp_url) as client:
        trip_id = await new_trip(client)
        option = await first_flight(client, min_seats=4)  # still listed after taking 2
        await book_confirmed(client, {"trip_id": trip_id, "quote_id": option["quote_id"]})
        again = await search(client, option["_date"])
        fresh = next(r for r in again["results"] if r["flight"] == option["flight"])
        out = await call(client, "book_item", {"trip_id": trip_id, "quote_id": fresh["quote_id"]})
        assert out["ok"] is False and "already has" in out["error"]
        assert len(out["alternatives"]) == 2


async def test_over_budget_warns_but_books(mcp_url):
    async with Client(mcp_url) as client:
        trip_id = await new_trip(client, budget=1000)
        option = await first_flight(client)
        first = await call(client, "book_item", {"trip_id": trip_id, "quote_id": option["quote_id"]})
        assert first["status"] == "awaiting_confirmation" and "over budget" in first["budget_warning"]
        out = await book_confirmed(client, {"trip_id": trip_id, "quote_id": option["quote_id"]})
        assert out["ok"] is True and "over its ₹1,000 budget" in out["budget_warning"]


async def test_plain_errors(mcp_url):
    async with Client(mcp_url) as client:
        trip_id = await new_trip(client)
        option = await first_flight(client)
        cases = [
            ("book_item", {"trip_id": "trp_doesnotexist", "quote_id": option["quote_id"]},
             "can't find trip"),
            ("book_item", {"trip_id": trip_id, "quote_id": "q_doesnotexist"}, "don't recognise"),
            ("get_trip_summary", {"trip_id": "trp_doesnotexist"}, "can't find trip"),
            ("verify_receipt", {"receipt_id": "rc_doesnotexist"}, "can't find receipt"),
            ("create_trip", {"budget_rupees": -5}, "budget"),
        ]
        for tool, args, needle in cases:
            out = await call(client, tool, args)
            assert out["ok"] is False and needle in out["error"], (tool, out)
            assert len(out["alternatives"]) == 2
            assert "Traceback" not in out["error"]


async def test_stay_and_activity_bookings_read_back(mcp_url):
    """Regression for the stay/activity reply bug found on the live server on 30 Nov."""
    async with Client(mcp_url) as client:
        trip_id = await new_trip(client, budget=80000)
        start = date.fromisoformat(DATE)
        for k in range(FALLBACK_DAYS):  # other trips can fill Kochi's hotels on the shared server
            day = start + timedelta(days=k)
            stay = await call(client, "search_stays", {
                "city": "Kochi", "check_in": day.isoformat(),
                "check_out": (day + timedelta(days=3)).isoformat(), "guests": 2})
            if stay["count"] >= 1:
                break
        assert stay["count"] >= 1, stay
        act = await call(client, "search_activities", {"city": "Kochi", "date": day.isoformat(),
                                                       "participants": 2})
        for option in (stay["results"][0], act["results"][0]):
            out = await book_confirmed(client, {"trip_id": trip_id,
                                                "quote_id": option["quote_id"]})
            assert out["ok"] is True, out
            check = await call(client, "verify_receipt",
                               {"receipt_id": out["receipt"]["receipt_id"]})
            assert check["valid"] is True
        summary = await call(client, "get_trip_summary", {"trip_id": trip_id})
        assert summary["item_count"] == 2 and summary["receipt_chain"] == "intact"
