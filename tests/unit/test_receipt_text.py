"""D30 readable receipts and the D28 reset record (previous chain in the hashed payload)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from twostep import confirm_and_book
from receipts.domain import booking, changes, reset, search, trips
from receipts.domain import receipts as rc
from receipts.domain.receipt_text import receipt_text
from receipts.errors import DomainError
from receipts.models import Receipt, Trip


def new_trip(db, now, label="Goa test"):
    rid = trips.create(db, budget_rupees=120000, travellers=2, home_city=None, label=label,
                       preferences=None, now=now)
    return db.get(Receipt, rid).trip_id, rid


def flight_options(db, now):
    return search.search_flights(db, origin="BOM", destination="GOI", date="2027-01-15",
                                 passengers=2, max_price_rupees=None, sort_by="price", limit=4,
                                 now=now)["results"]


def common(t: str, rid: str, seq: int, action: str):
    assert t.startswith("RECEIPT - Receipts, Not Promises (sample data)")
    assert f"Receipt #{seq} in this trip's chain: {rid}" in t
    assert f"Action: {action}" in t
    assert "IST" in t and "Hash: " in t and "Previous hash: " in t
    assert "Re-read from the database at " in t
    assert f'Check it: verify_receipt("{rid}")' in t
    assert "WARNING" not in t


def test_create_trip_receipt(db, now):
    trip_id, rid = new_trip(db, now)
    t = receipt_text(db, rid)
    common(t, rid, 1, "Trip created")
    assert f'Trip: {trip_id[:8]}…{trip_id[-4:]} ("Goa test")' in t and trip_id not in t
    assert "Budget: ₹1,20,000 for 2 traveller(s)" in t


def test_book_receipt(db, now):
    trip_id, _ = new_trip(db, now)
    opt = flight_options(db, now)[0]
    rid, _ = confirm_and_book(db, trip_id=trip_id, quote_id=opt["quote_id"], now=now)
    bk = db.get(Receipt, rid).booking_id
    t = receipt_text(db, rid)
    common(t, rid, 2, "Booking")
    assert f"Booked: {opt['flight']} from Mumbai to Goa for 2 passenger(s)" in t
    assert "When: 15 Jan 2027" in t and f"Booking id: {bk} (status now: confirmed)" in t
    assert f"Charge: {opt['quoted_price']}" in t and "Refund: ₹0" in t
    assert f"Net: {opt['quoted_price']}" in t
    assert f"Trip total after: {opt['quoted_price']} of ₹1,20,000 budget" in t
    assert "Policy:" not in t
    assert booking.reply(db, rid, False)["receipt_text"].split("Re-read")[0] == t.split("Re-read")[0]


def test_change_receipt(db, now):
    trip_id, _ = new_trip(db, now)
    opts = flight_options(db, now)
    rid, _ = confirm_and_book(db, trip_id=trip_id, quote_id=opts[0]["quote_id"], now=now)
    old = db.get(Receipt, rid).booking_id
    p = changes.preview(db, trip_id=trip_id, booking_id=old, action="change",
                        new_quote_id=opts[1]["quote_id"], now=now)
    rid2, _ = changes.approve(db, trip_id=trip_id, preview_id=p["preview_id"], action="change",
                              now=now)
    t = receipt_text(db, rid2)
    common(t, rid2, 3, "Change")
    assert f"Changed from: {opts[0]['flight']}" in t and f"(status now: replaced)" in t
    assert f"Changed to: {opts[1]['flight']}" in t
    assert f"Charge: {opts[1]['quoted_price']}" in t and f"Refund: {opts[0]['quoted_price']}" in t
    assert "Refund rule applied: It starts in" in t
    assert "Policy: Sample-data refund policy: full refund if cancelled at least 48 hours" in t
    assert "receipt_text" in changes.reply(db, rid2, False)


def test_cancel_receipt_within_48_hours(db, now):
    trip_id, _ = new_trip(db, now)
    opt = flight_options(db, now)[0]
    rid, _ = confirm_and_book(db, trip_id=trip_id, quote_id=opt["quote_id"], now=now)
    bk = db.get(Receipt, rid).booking_id
    late = db.get(Receipt, rid).payload["booking"]["item"]["starts_at"]
    from datetime import datetime
    when = datetime.fromisoformat(late) - timedelta(hours=10)
    p = changes.preview(db, trip_id=trip_id, booking_id=bk, action="cancel", new_quote_id=None,
                        now=when)
    rid2, _ = changes.approve(db, trip_id=trip_id, preview_id=p["preview_id"], action="cancel",
                              now=when)
    t = receipt_text(db, rid2)
    common(t, rid2, 3, "Cancellation")
    assert f"Cancelled: {opt['flight']}" in t and "(status now: cancelled)" in t
    assert "Charge: ₹0" in t and "refund is 50%" in t
    assert "Policy: Sample-data refund policy" in t


def test_reset_receipt_records_previous_chain(db, now):
    trip_id, _ = new_trip(db, now)
    opt = flight_options(db, now)[0]
    confirm_and_book(db, trip_id=trip_id, quote_id=opt["quote_id"], now=now)
    last = db.scalar(select(Receipt).where(Receipt.trip_id == trip_id)
                     .order_by(Receipt.seq.desc()).limit(1))
    last_hash, last_seq = last.hash, last.seq

    rid, counts = reset.reset(db, trip_id, now)

    r = db.get(Receipt, rid)
    prev = r.payload["previous_chain"]
    assert prev["length"] == 2 and prev["last_seq"] == last_seq
    assert prev["last_hash"] == last_hash and prev["reset_at"] == r.payload["issued_at"]
    assert rc.verify(db, rid)["valid"] is True
    t = receipt_text(db, rid)
    common(t, rid, 1, "Demo reset")
    assert f"Previous chain: 2 receipt(s), last hash {last_hash}" in t
    assert "Demo-only: the old receipts were deleted and can no longer be verified." in t
    out = reset.reply(db, rid, counts)
    assert out["demo_only"].startswith("reset_demo_data is a demo-only tool")
    assert "recorded as receipt #1 of the new chain" in out["demo_only"]
    assert out["previous_chain"] == {"receipts": 2, "last_hash": last_hash}
    assert "Show receipt_text" in out["next_step"] and "demo-only" in out["next_step"]


def test_previous_chain_is_covered_by_the_hash(db, now):
    trip_id, _ = new_trip(db, now)
    rid, _ = reset.reset(db, trip_id, now)
    db.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))  # run pending deferred FK checks first
    db.execute(text("ALTER TABLE receipts DISABLE TRIGGER receipts_no_update"))
    db.execute(text("UPDATE receipts SET payload = jsonb_set(payload, "
                    "'{previous_chain,length}', '99') WHERE id = :id"), {"id": rid})
    db.execute(text("ALTER TABLE receipts ENABLE TRIGGER receipts_no_update"))
    db.expire_all()
    assert rc.verify(db, rid)["valid"] is False


def test_tampered_receipt_text_says_so(db, now):
    trip_id, _ = new_trip(db, now)
    opt = flight_options(db, now)[0]
    rid, _ = confirm_and_book(db, trip_id=trip_id, quote_id=opt["quote_id"], now=now)
    db.execute(text("ALTER TABLE receipts DISABLE TRIGGER receipts_no_update"))
    db.execute(text("UPDATE receipts SET payload = jsonb_set(payload, "
                    "'{totals,net_paise}', '100') WHERE id = :id"), {"id": rid})
    db.execute(text("ALTER TABLE receipts ENABLE TRIGGER receipts_no_update"))
    db.expire_all()
    t = receipt_text(db, rid)
    assert t.startswith("WARNING: THIS RECEIPT DOES NOT CHECK OUT.")
    assert "does NOT check out" in t.splitlines()[1]


def test_unknown_receipt(db):
    with pytest.raises(DomainError, match="can't find receipt"):
        receipt_text(db, "rc_nope")


# --- tool descriptions and the read-only page ---------------------------------------


async def test_descriptions_say_show_receipt_text_and_demo_only():
    from mcp import Client

    from receipts.server import mcp

    async with Client(mcp) as client:
        tools = {t.name: t.description for t in (await client.list_tools()).tools}
    # D50: write tools now reply briefly (receipt id, number and link); the full receipt text
    # is one call away in get_receipt, which still says to show it as it is.
    assert "receipt_text to the user as" in tools["get_receipt"]
    for name in ("book_item", "change_booking", "cancel_booking", "reset_demo_data"):
        assert "receipt_text to the user as" not in tools[name], name
    assert "Reset is a demo-only tool" in tools["reset_demo_data"]
    assert "recorded as receipt #1 of the new chain" in tools["reset_demo_data"]
    assert "verify_receipt" in tools["get_receipt"]


def test_receipt_page_needs_no_login(seeded, now):
    from starlette.testclient import TestClient

    from receipts.server import starlette_app

    with Session(seeded) as s:
        rid = trips.create(s, budget_rupees=5000, travellers=1, home_city=None,
                           label="page test", preferences=None, now=now)
        trip_id = s.get(Receipt, rid).trip_id
        s.commit()
    try:
        client = TestClient(starlette_app)
        r = client.get(f"/receipt/{rid}")
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
        assert f"Receipt #1 in this trip's chain: {rid}" in r.text
        assert "noindex" in r.headers["x-robots-tag"]
        missing = client.get("/receipt/rc_doesnotexist")
        assert missing.status_code == 404 and "can't find receipt" in missing.text
    finally:
        with Session(seeded) as s:
            s.execute(delete(Trip).where(Trip.id == trip_id))
            s.commit()
