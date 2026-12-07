"""Pre-demo audit, batch 2: B12 (exact boundaries), B13 (busy and unknown outcomes), C17
(annotations and wording), B8 (did you mean), and create_trip showing the full trip_id."""

from __future__ import annotations

from datetime import timedelta

import pytest
from mcp import Client
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from receipts.domain import booking, changes, reset, search, trips
from receipts.domain import receipts as rc
from receipts.domain.cities import resolve_city
from receipts.domain.formatting import ist
from receipts.errors import DomainError, safe_tool
from receipts.models import Booking, Inventory, Preview, QuoteLine, Receipt, Trip
from twostep import confirm_and_book

NEAR = "2026-12-01"
FAR = "2027-01-15"


def new_trip(db, now):
    rid = trips.create(db, budget_rupees=500000, travellers=1, home_city=None,
                       label="audit 2", preferences=None, now=now)
    return db.get(Receipt, rid).trip_id


def flights(db, now, date=NEAR, origin="BOM", dest="DEL"):
    return search.search_flights(db, origin=origin, destination=dest, date=date, passengers=1,
                                 max_price_rupees=None, sort_by="departure", limit=10,
                                 now=now)["results"]


def book(db, now, trip_id, quote_id):
    rid, _ = confirm_and_book(db, trip_id=trip_id, quote_id=quote_id, now=now)
    return db.get(Receipt, rid).booking_id


def cancel_preview(db, now, trip_id, bid):
    out = changes.preview(db, trip_id=trip_id, booking_id=bid, action="cancel",
                          new_quote_id=None, now=now)
    return out, db.get(Preview, out["preview_id"]).payload


# --- B12: "until X" includes X --------------------------------------------------------


def test_exactly_48_hours_before_is_full_and_one_second_later_is_half(db, now):
    trip_id = new_trip(db, now)
    q = flights(db, now, FAR)[0]
    bid = book(db, now, trip_id, q["quote_id"])
    start = db.scalar(select(func.min(Inventory.starts_at))
                      .join(QuoteLine, QuoteLine.inventory_id == Inventory.id)
                      .where(QuoteLine.quote_id == q["quote_id"]))
    edge = start - timedelta(hours=48)
    _, at = cancel_preview(db, edge, trip_id, bid)
    _, after = cancel_preview(db, edge + timedelta(seconds=1), trip_id, bid)
    assert (at["refund_percent"], after["refund_percent"]) == (100, 50)


def test_the_regret_window_includes_its_last_second(db, now):
    trip_id = new_trip(db, now)
    a, b = flights(db, now)[:2]
    bid_a = book(db, now, trip_id, a["quote_id"])
    bid_b = book(db, now, trip_id, b["quote_id"])
    edge = now + timedelta(minutes=60)

    out, pay = cancel_preview(db, edge, trip_id, bid_a)
    assert pay["refund_basis"]["type"] == "regret_window" and pay["refund_percent"] == 100
    assert out["preview_expires_at"] == ist(edge)
    rid, dup = changes.approve(db, trip_id=trip_id, preview_id=out["preview_id"],
                               action="cancel", now=edge)       # usable at its expiry time
    assert dup is False and db.get(Receipt, rid).action == "cancel"

    _, late = cancel_preview(db, edge + timedelta(seconds=1), trip_id, bid_b)
    assert late["refund_basis"]["type"] == "policy" and late["refund_percent"] == 50


def test_free_until_shows_the_last_free_moment(db, now):
    trip_id = new_trip(db, now)
    bid = book(db, now, trip_id, flights(db, now)[0]["quote_id"])
    edge = now + timedelta(minutes=60)

    def terms(t):
        return next(i for i in trips.summary(db, trip_id, t)["items"]
                    if i["booking_id"] == bid)["cancellation"]

    assert terms(edge)["free_cancellation_until"] == ist(edge)
    assert terms(edge)["refund_if_cancelled_now"].endswith("(100%)")
    late = terms(edge + timedelta(seconds=1))
    assert late["free_cancellation_until"] is None
    assert late["refund_if_cancelled_now"].endswith("(50%)")


def test_a_quote_and_its_confirmation_work_at_their_expiry_time(db, now):
    trip_id = new_trip(db, now)
    q = flights(db, now, FAR)[0]
    first = booking.request_confirmation(db, trip_id=trip_id, quote_id=q["quote_id"], now=now)
    edge = now + timedelta(minutes=15)
    assert first["confirmation_expires_at"] == ist(edge)
    _, dup = booking.book(db, trip_id=trip_id, quote_id=q["quote_id"],
                          confirmation_id=first["confirmation_id"], now=edge)
    assert dup is False
    q2 = flights(db, now, FAR, origin="DEL", dest="BOM")[0]
    later = edge + timedelta(seconds=1)
    # D53: step 1 with an expired quote refreshes it and asks again; step 2 never books
    # the expired one.
    again = booking.request_confirmation(db, trip_id=trip_id, quote_id=q2["quote_id"], now=later)
    assert again["quote_refreshed"]["old_quote_id"] == q2["quote_id"]
    assert again["quote_id"] != q2["quote_id"] and again["needs_confirmation"] is True
    with pytest.raises(DomainError, match="expired"):
        booking.book(db, trip_id=trip_id, quote_id=q2["quote_id"],
                     confirmation_id=again["confirmation_id"], now=later)


# --- B13: a locked trip says "busy, retry"; an unknown outcome doesn't overclaim -------


@pytest.fixture
def committed_trip(seeded, now):
    """A trip with one confirmed flight, committed, so a second connection can lock it."""
    with Session(seeded) as s:
        trip_id = new_trip(s, now)
        qs = flights(s, now, FAR, origin="DEL", dest="BLR")
        bid = book(s, now, trip_id, qs[0]["quote_id"])
        nxt = booking.request_confirmation(s, trip_id=trip_id, quote_id=qs[1]["quote_id"],
                                           now=now)
        pv = changes.preview(s, trip_id=trip_id, booking_id=bid, action="cancel",
                             new_quote_id=None, now=now)
        s.commit()
    yield {"trip_id": trip_id, "quote_id": qs[1]["quote_id"],
           "confirmation_id": nxt["confirmation_id"], "preview_id": pv["preview_id"]}
    with Session(seeded) as s:
        reset.reset(s, trip_id, now)
        s.execute(delete(Trip).where(Trip.id == trip_id))
        s.commit()


def _locked(seeded, trip_id):
    conn = seeded.connect()
    tx = conn.begin()
    conn.execute(text("SELECT id FROM trips WHERE id = :t FOR UPDATE"), {"t": trip_id})
    return conn, tx


def test_book_says_busy_and_safe_to_retry_while_the_trip_is_locked(seeded, now, committed_trip):
    t = committed_trip
    conn, tx = _locked(seeded, t["trip_id"])
    try:
        with Session(seeded) as s:
            with pytest.raises(DomainError, match="busy") as e:
                booking.book(s, trip_id=t["trip_id"], quote_id=t["quote_id"],
                             confirmation_id=t["confirmation_id"], now=now)
            s.rollback()
        assert "Nothing was booked" in e.value.message
        assert "same quote_id and confirmation_id" in e.value.alternatives[0]
    finally:
        tx.rollback()
        conn.close()
    with Session(seeded) as s:                 # nothing half-booked; the retry works
        assert s.scalar(select(func.count()).select_from(Booking)
                        .where(Booking.trip_id == t["trip_id"])) == 1
        _, dup = booking.book(s, trip_id=t["trip_id"], quote_id=t["quote_id"],
                              confirmation_id=t["confirmation_id"], now=now)
        s.commit()
    assert dup is False


def test_cancel_says_busy_and_names_cancel_booking(seeded, now, committed_trip):
    t = committed_trip
    conn, tx = _locked(seeded, t["trip_id"])
    try:
        with Session(seeded) as s:
            with pytest.raises(DomainError, match="busy") as e:
                changes.approve(s, trip_id=t["trip_id"], preview_id=t["preview_id"],
                                action="cancel", now=now)
            s.rollback()
        assert "Nothing was changed" in e.value.message
        assert "cancel_booking again with the same preview_id" in e.value.alternatives[0]
        assert "book_item" not in e.value.alternatives[0]
    finally:
        tx.rollback()
        conn.close()


def test_an_unexpected_error_does_not_claim_nothing_changed():
    @safe_tool
    def tool():
        raise ConnectionError("server closed the connection during COMMIT")

    out = tool()
    assert out["ok"] is False and "may or may not have been saved" in out["error"]
    assert "Nothing was changed" not in out["error"] and "COMMIT" not in out["error"]
    assert "get_trip_summary" in out["alternatives"][0]
    assert "never charges or refunds twice" in out["alternatives"][1]


# --- C17 ------------------------------------------------------------------------------


async def test_change_booking_is_marked_destructive():
    from receipts.server import mcp

    async with Client(mcp) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    for name in ("change_booking", "cancel_booking", "reset_demo_data", "break_my_trip"):
        assert tools[name].annotations.destructive_hint is True, name


def test_unknown_receipt_wording_names_every_write(db):
    with pytest.raises(DomainError) as e:
        rc.verify(db, "rc_doesnotexist")
    assert "every write" in e.value.message and "change_booking" in e.value.message


# --- B8 -------------------------------------------------------------------------------


@pytest.mark.parametrize("typo,city", [("Mumbaai", "Mumbai"), ("Banglore", "Bengaluru"),
                                       ("Chenai", "Chennai"), ("Kolkatta", "Kolkata")])
def test_typos_get_a_did_you_mean_in_the_error_itself(typo, city):
    with pytest.raises(DomainError) as e:
        resolve_city(typo)
    assert f"Did you mean {city}?" in e.value.message


def test_dilli_is_delhi_and_far_off_names_get_no_guess():
    assert resolve_city("Dilli").code == "DEL"
    assert resolve_city("Paris").country == "France"  # D49: global places
    with pytest.raises(DomainError) as e:
        resolve_city("Qwertyville")
    assert "Did you mean" not in e.value.message


# --- create_trip: show the full trip_id -------------------------------------------------


async def test_create_trip_tells_the_assistant_to_show_the_full_trip_id(seeded):
    from receipts.server import mcp

    async with Client(mcp) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
        out = (await client.call_tool("create_trip", {"budget_rupees": 5000,
                                                      "detail": "full"})).structured_content
    try:
        d = tools["create_trip"].description
        assert "FULL trip_id" in d and "any chat" in d
        assert out["trip_id"] in out["next_step"] and "any chat" in out["next_step"]
        assert out["trip_id"] not in out["receipt_text"]     # receipts stay shortened
    finally:
        with Session(seeded) as s:
            s.execute(delete(Trip).where(Trip.id == out["trip_id"]))
            s.commit()
