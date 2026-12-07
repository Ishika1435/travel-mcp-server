"""D52: plan_trip, destination_info and search_transfers through the MCP layer."""

from __future__ import annotations

import time

from mcp import Client


async def _call(name: str, args: dict) -> dict:
    from receipts.server import mcp

    async with Client(mcp) as client:
        return (await client.call_tool(name, args)).structured_content


async def test_destination_info_is_instant_and_labels_sample_data(seeded):
    out = await _call("destination_info", {"city": "Lisbon", "from_city": "Kochi"})
    assert out["ok"] is True and out["country"] == "Portugal"
    assert out["time_zone"] == "Europe/Lisbon" and out["utc_offset"].startswith("UTC")
    assert out["nearby_cities"] and out["things_to_do"] and "hotel" in out["stay_types"]
    assert "via" in out["getting_there"]
    assert "synthetic" in out["source"] and "Sample data" in out["summary"]


async def test_destination_info_unknown_city_is_a_plain_error(seeded):
    out = await _call("destination_info", {"city": "Qwertyville"})
    assert out["ok"] is False and "Qwertyville" in out["error"]


async def test_plan_trip_one_call_gives_flights_stays_activities_and_packages(seeded):
    started = time.perf_counter()
    out = await _call("plan_trip", {"origin": "Mumbai", "destination": "Paris",
                                    "depart": "2027-05-10", "return_date": "2027-05-14",
                                    "travellers": 2, "budget_rupees": 400000})
    assert time.perf_counter() - started < 3
    assert out["ok"] is True
    for key in ("outbound_flights", "return_flights", "stays", "activities"):
        assert key in out, key
    assert out["stays"]["count"] >= 1 and out["packages"]
    p = out["packages"][0]
    assert p["items"] and all(i["quote_id"] for i in p["items"]) and "fits_budget" in p
    s = out["summary"]
    assert "nothing booked" in s and "| # |" in s and "Packages" in s
    assert len(s) < 4000


async def test_plan_trip_then_book_a_package_item(seeded):
    created = await _call("create_trip", {"budget_rupees": 400000, "travellers": 1})
    trip = created["trip_id"]
    try:
        out = await _call("plan_trip", {"origin": "Delhi", "destination": "Goa",
                                        "depart": "2027-02-10", "nights": 2})
        qid = out["packages"][0]["items"][0]["quote_id"]
        step1 = await _call("book_item", {"trip_id": trip, "quote_id": qid})
        assert step1["ok"] and step1["needs_confirmation"] is True
        step2 = await _call("book_item", {"trip_id": trip, "quote_id": qid,
                                          "confirmation_id": step1["confirmation_id"]})
        assert step2["ok"] and step2["status"] == "confirmed"
    finally:
        await _call("reset_demo_data", {"trip_id": trip})


async def test_search_transfers_lists_only_transfers(seeded):
    out = await _call("search_transfers", {"city": "London", "date": "2027-05-10",
                                           "passengers": 2, "detail": "full"})
    assert out["ok"] and out["count"] >= 1
    assert all(r["category"] == "transfer" for r in out["results"])


async def test_stay_filters_reach_the_tool(seeded):
    out = await _call("search_stays", {"city": "Goa", "check_in": "2027-02-10",
                                       "check_out": "2027-02-12", "guests": 6,
                                       "property_type": "villa", "amenities": ["private pool"]})
    assert out["ok"] and out["count"] >= 1
    assert all(r["property_type"] == "villa" and r["rooms"] == 1 for r in out["results"])
