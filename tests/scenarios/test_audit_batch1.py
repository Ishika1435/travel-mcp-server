"""Audit batch 1 against the deployed server: A1, A3, B7 and the B9 traveller warning.
Uses throwaway trips that reset themselves."""

from __future__ import annotations

import httpx
from live_twostep import book_confirmed
from mcp import Client


async def call(client: Client, tool: str, args: dict) -> dict:
    out = (await client.call_tool(tool, args)).structured_content
    assert out is not None
    return out


async def test_a_receipt_never_gives_away_its_trip(mcp_url):
    base = mcp_url.rsplit("/mcp", 1)[0]
    async with Client(mcp_url) as client:
        trip = await call(client, "create_trip", {"budget_rupees": 60000, "travellers": 1,
                                                  "label": "audit A1 (throwaway)"})
        trip_id = trip["trip_id"]
        flights = await call(client, "search_flights", {"origin": "Delhi", "destination": "Mumbai",
                                                        "date": "2027-03-12", "passengers": 1})
        booked = await book_confirmed(client, {"trip_id": trip_id,
                                               "quote_id": flights["results"][0]["quote_id"]})
        rid = booked["receipt"]["receipt_id"]
        assert trip_id not in booked["receipt_text"]
        for tool in ("get_receipt", "verify_receipt"):
            out = await call(client, tool, {"receipt_id": rid})
            assert out["ok"] and trip_id not in str(out), (tool, out)
        check = await call(client, "verify_receipt", {"receipt_id": rid})
        assert check["valid"] is True and check["trip"] == f"{trip_id[:8]}…{trip_id[-4:]}"
        page = httpx.get(f"{base}/receipt/{rid}", timeout=20)
        assert page.status_code == 200 and trip_id not in page.text
        await call(client, "reset_demo_data", {"trip_id": trip_id})


async def test_get_mcp_is_405_and_clients_still_work(mcp_url):
    r = httpx.get(mcp_url, headers={"Accept": "text/event-stream"}, timeout=20)
    assert r.status_code == 405 and r.headers["allow"] == "POST"
    async with Client(mcp_url) as client:       # the official client still connects
        assert (await call(client, "ping", {}))["ok"] is True


async def test_wrong_types_are_plain_ok_false(mcp_url):
    async with Client(mcp_url) as client:
        for tool, args, needle in [
            ("create_trip", {"budget_rupees": "abc"}, "budget_rupees must be a number"),
            ("create_trip", {"budget_rupees": None}, "budget_rupees must be a number"),
            ("create_trip", {}, "budget_rupees is missing"),
            ("book_item", {"trip_id": "trp_x"}, "quote_id is missing"),
        ]:
            result = await client.call_tool(tool, args)
            out = result.structured_content
            assert not result.is_error and out["ok"] is False and needle in out["error"], out
            assert "pydantic" not in out["error"]


async def test_traveller_count_mismatch_is_flagged(mcp_url):
    async with Client(mcp_url) as client:
        trip = await call(client, "create_trip", {"budget_rupees": 60000, "travellers": 1,
                                                  "label": "audit B9 (throwaway)"})
        flights = await call(client, "search_flights", {"origin": "Mumbai", "destination": "Goa",
                                                        "date": "2027-03-20", "passengers": 3})
        first = await call(client, "book_item", {"trip_id": trip["trip_id"],
                                                 "quote_id": flights["results"][0]["quote_id"]})
        assert first["status"] == "awaiting_confirmation"
        assert "3 passenger(s)" in first["traveller_warning"]
        await call(client, "reset_demo_data", {"trip_id": trip["trip_id"]})
