"""S7 (D49, D51, D52): a global trip over HTTP. destination_info, one plan_trip call, book an
international flight from the plan, an honest email status, local times, a verified receipt.

Safe against any server: one throwaway trip, reset at the end. Email assertions adapt to the
server's EMAIL_MODE (off: 'disabled'; log or brevo: 'queued'); nothing claims 'sent' here.
"""

from __future__ import annotations

import time
from datetime import date, timedelta

import pytest
from mcp import Client

pytestmark = pytest.mark.brief
DAY = date.today() + timedelta(days=60)


async def call(client: Client, tool: str, args: dict) -> dict:
    return (await client.call_tool(tool, args)).structured_content


async def test_global_plan_book_email_and_verify(mcp_url):
    async with Client(mcp_url) as client:
        info = await call(client, "destination_info", {"city": "Paris", "from_city": "Mumbai"})
        assert info["ok"] and info["country"] == "France" and info["time_zone"] == "Europe/Paris"
        assert "getting_there" in info and info["summary"]

        started = time.perf_counter()
        plan = await call(client, "plan_trip", {
            "origin": "Mumbai", "destination": "Paris", "depart": DAY.isoformat(),
            "return_date": (DAY + timedelta(days=4)).isoformat(), "travellers": 2,
            "budget_rupees": 500000})
        assert time.perf_counter() - started < 5
        assert plan["ok"] and plan["packages"] and "Packages" in plan["summary"]

        trip = await call(client, "create_trip", {"budget_rupees": 500000, "travellers": 2,
                                                  "label": "S7 global (throwaway)"})
        trip_id = trip["trip_id"]
        try:
            saved = await call(client, "set_contact_email", {
                "trip_id": trip_id, "email": "s7-scenario@example.com", "consent": True})
            assert saved["ok"] and saved["email"] == "s***@example.com"

            flight = next(i for i in plan["packages"][0]["items"] if i["kind"] == "flight")
            step1 = await call(client, "book_item", {"trip_id": trip_id,
                                                     "quote_id": flight["quote_id"]})
            assert step1["ok"] and step1["needs_confirmation"]
            assert step1["details"]["starts"].endswith("IST")
            assert step1["details"]["ends"].endswith(("CET", "CEST"))
            booked = await call(client, "book_item", {
                "trip_id": trip_id, "quote_id": flight["quote_id"],
                "confirmation_id": step1["confirmation_id"]})
            assert booked["ok"] and booked["status"] == "confirmed"
            email = booked["email"]
            assert email["status"] in ("queued", "disabled")
            assert "s7-scenario@example.com" not in str(booked)

            summ = await call(client, "get_trip_summary", {"trip_id": trip_id})
            if email["status"] == "queued":
                assert summ["emails"] and summ["emails"][0]["to"] == "s***@example.com"
                assert summ["emails"][0]["status"] in ("queued", "sending", "logged", "sent",
                                                       "failed")
            check = await call(client, "verify_receipt",
                               {"receipt_id": booked["receipt"]["receipt_id"]})
            assert check["valid"] is True
        finally:
            await client.call_tool("reset_demo_data", {"trip_id": trip_id})
