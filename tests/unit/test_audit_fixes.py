"""Pre-demo audit, batch 1: A1 (no full trip_id from a receipt), B9 (started items and
traveller count), B7 (wrong types become plain ok: false), A3 (GET /mcp is 405)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from mcp import Client
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from receipts.domain import booking, changes, search, trips
from receipts.domain import receipts as rc
from receipts.domain.receipt_text import receipt_text
from receipts.errors import DomainError
from receipts.models import Inventory, QuoteLine, Receipt, Trip
from twostep import confirm_and_book

NEAR = "2026-12-01"
FAR = "2027-01-15"


def new_trip(db, now, travellers=1):
    rid = trips.create(db, budget_rupees=500000, travellers=travellers, home_city=None,
                       label="audit", preferences=None, now=now)
    return db.get(Receipt, rid).trip_id


def flights(db, now, date=NEAR, passengers=1, origin="BOM", dest="DEL"):
    return search.search_flights(db, origin=origin, destination=dest, date=date,
                                 passengers=passengers, max_price_rupees=None,
                                 sort_by="departure", limit=10, now=now)["results"]


def starts_of(db, quote_id):
    return db.scalar(select(func.min(Inventory.starts_at))
                     .join(QuoteLine, QuoteLine.inventory_id == Inventory.id)
                     .where(QuoteLine.quote_id == quote_id))


# --- A1 ---------------------------------------------------------------------------


def test_receipt_text_and_verify_never_show_the_full_trip_id(db, now):
    trip_id = new_trip(db, now)
    rid, _ = confirm_and_book(db, trip_id=trip_id, quote_id=flights(db, now)[0]["quote_id"],
                              now=now)
    text = receipt_text(db, rid)
    assert trip_id not in text and f"Trip: {trip_id[:8]}…{trip_id[-4:]}" in text
    check = rc.verify(db, rid)
    assert check["valid"] is True                       # verification still works
    assert "trip_id" not in check and trip_id not in str(check)
    assert check["trip"] == f"{trip_id[:8]}…{trip_id[-4:]}"
    assert booking.reply(db, rid, False)["receipt_text"] == text


async def test_get_receipt_tool_never_shows_the_full_trip_id(seeded, now):
    from receipts.server import mcp

    with Session(seeded) as s:
        trip_id = new_trip(s, now)
        rid = s.scalar(select(Receipt.id).where(Receipt.trip_id == trip_id))
        s.commit()
    try:
        async with Client(mcp) as client:
            for tool in ("get_receipt", "verify_receipt"):
                out = (await client.call_tool(tool, {"receipt_id": rid})).structured_content
                assert out["ok"] and trip_id not in str(out), (tool, out)
            assert out["valid"] is True
    finally:
        with Session(seeded) as s:
            s.execute(delete(Trip).where(Trip.id == trip_id))
            s.commit()


def test_public_receipt_page_never_shows_the_full_trip_id(seeded, now):
    from starlette.testclient import TestClient

    from receipts.server import starlette_app

    with Session(seeded) as s:
        trip_id = new_trip(s, now)
        rid = s.scalar(select(Receipt.id).where(Receipt.trip_id == trip_id))
        s.commit()
    try:
        page = TestClient(starlette_app).get(f"/receipt/{rid}")
        assert page.status_code == 200 and trip_id not in page.text
        assert f"{trip_id[:8]}…{trip_id[-4:]}" in page.text
    finally:
        with Session(seeded) as s:
            s.execute(delete(Trip).where(Trip.id == trip_id))
            s.commit()


# --- B9: started items --------------------------------------------------------------


def _quote_ten_minutes_before(db, now):
    start = starts_of(db, flights(db, now)[0]["quote_id"])
    t0 = start - timedelta(minutes=10)
    title = flights(db, now)[0]["flight"]
    q = next(r for r in flights(db, t0) if r["flight"] == title)
    return q, start, t0


def test_step_one_refuses_an_item_that_has_started(db, now):
    trip_id = new_trip(db, now)
    q, start, _ = _quote_ten_minutes_before(db, now)
    with pytest.raises(DomainError, match="has already started") as e:
        booking.request_confirmation(db, trip_id=trip_id, quote_id=q["quote_id"],
                                     now=start + timedelta(minutes=1))
    assert "Nothing was booked" in e.value.message


def test_step_two_refuses_an_item_that_started_after_it_was_confirmed(db, now):
    trip_id = new_trip(db, now)
    q, start, t0 = _quote_ten_minutes_before(db, now)
    cf = booking.request_confirmation(db, trip_id=trip_id, quote_id=q["quote_id"],
                                      now=t0)["confirmation_id"]
    with pytest.raises(DomainError, match="has already started"):
        booking.book(db, trip_id=trip_id, quote_id=q["quote_id"], confirmation_id=cf,
                     now=start + timedelta(minutes=1))
    assert db.get(Trip, trip_id).version == 1


def test_preview_change_refuses_a_new_option_that_has_started(db, now):
    trip_id = new_trip(db, now)
    rid, _ = confirm_and_book(db, trip_id=trip_id, quote_id=flights(db, now, FAR)[0]["quote_id"],
                              now=now)
    bid = db.get(Receipt, rid).booking_id
    q, start, _ = _quote_ten_minutes_before(db, now)
    with pytest.raises(DomainError, match="can't be the new booking"):
        changes.preview(db, trip_id=trip_id, booking_id=bid, action="change",
                        new_quote_id=q["quote_id"], now=start + timedelta(minutes=1))


# --- B9: traveller count ------------------------------------------------------------


def test_step_one_warns_when_the_quote_is_for_a_different_number_of_people(db, now):
    trip_id = new_trip(db, now, travellers=1)
    q = flights(db, now, FAR, passengers=3)[0]
    first = booking.request_confirmation(db, trip_id=trip_id, quote_id=q["quote_id"], now=now)
    w = first["traveller_warning"]
    assert "3 passenger(s)" in w and "1 traveller(s)" in w and "passengers=1" in w
    assert "traveller_warning" in first["next_step"]

    same = flights(db, now, FAR, passengers=1, origin="DEL", dest="BOM")[0]
    assert "traveller_warning" not in booking.request_confirmation(
        db, trip_id=trip_id, quote_id=same["quote_id"], now=now)

    stay = search.search_stays(db, city="Goa", check_in=FAR, check_out="2027-01-17", guests=4,
                               max_price_per_night_rupees=None, min_rating=None,
                               sort_by="price", limit=2, now=now)["results"][0]
    out = booking.request_confirmation(db, trip_id=trip_id, quote_id=stay["quote_id"], now=now)
    assert "4 guest(s)" in out["traveller_warning"]


# --- B7: every case from the audit --------------------------------------------------

B7_CASES = [
    ("create_trip", {"budget_rupees": "abc"}, "budget_rupees must be a number, but got 'abc'"),
    ("create_trip", {"budget_rupees": None}, "budget_rupees must be a number, but got nothing"),
    ("create_trip", {"budget_rupees": 5000, "travellers": "two"},
     "travellers must be a whole number, but got 'two'"),
    ("create_trip", {}, "budget_rupees is missing"),
    ("search_flights", {"origin": "Delhi", "destination": "Mumbai", "date": 20270316},
     "date must be text, but got 20270316"),
    ("book_item", {"trip_id": "trp_x"}, "quote_id is missing"),
]


@pytest.mark.parametrize("tool,args,needle", B7_CASES)
async def test_wrong_types_and_missing_arguments_are_plain_ok_false(tool, args, needle):
    from receipts.server import mcp

    async with Client(mcp) as client:
        result = await client.call_tool(tool, args)
    out = result.structured_content
    assert result.is_error is False and out["ok"] is False, out
    assert needle in out["error"] and "Nothing was changed" in out["error"]
    assert len(out["alternatives"]) == 2
    for leak in ("pydantic", "Arguments", "input_type", "Traceback", "type="):
        assert leak not in out["error"], (leak, out["error"])


# --- A3 ---------------------------------------------------------------------------


def test_get_mcp_is_405_and_post_still_works():
    from starlette.testclient import TestClient

    from receipts.server import app

    with TestClient(app) as client:
        r = client.get("/mcp", headers={"Accept": "text/event-stream"})
        assert r.status_code == 405 and r.headers["allow"] == "POST"
        ping = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                         "params": {"name": "ping", "arguments": {}}},
                           headers={"Accept": "application/json, text/event-stream"})
        assert ping.status_code == 200 and "Receipts, Not Promises is up" in ping.text
