"""D28: reset_demo_data touches only the trip it is given."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from twostep import confirm_and_book
from receipts.domain import booking, changes, reset, search, trips
from receipts.domain import receipts as rc
from receipts.errors import DomainError
from receipts.models import (
    Booking, BookingLine, Inventory, LedgerEntry, Preview, Receipt, Trip, TripItem,
)


def trip_with_bookings(db, now):
    rid = trips.create(db, budget_rupees=150000, travellers=2, home_city=None, label="r",
                       preferences="window seats", now=now)
    trip_id = db.get(Receipt, rid).trip_id
    f = search.search_flights(db, origin="BOM", destination="GOI", date="2027-01-20",
                              passengers=2, max_price_rupees=None, sort_by="price", limit=1,
                              now=now)["results"][0]
    s = search.search_stays(db, city="GOI", check_in="2027-01-20", check_out="2027-01-23",
                            guests=2, max_price_per_night_rupees=None, min_rating=None,
                            sort_by="price", limit=1, now=now)["results"][0]
    confirm_and_book(db, trip_id=trip_id, quote_id=f["quote_id"], now=now)
    confirm_and_book(db, trip_id=trip_id, quote_id=s["quote_id"], now=now)
    return trip_id


def held_by(db, trip_id):
    return {i: u for i, u in db.execute(
        select(BookingLine.inventory_id, BookingLine.units)
        .join(Booking, Booking.id == BookingLine.booking_id)
        .where(Booking.trip_id == trip_id, Booking.status == "confirmed")).all()}


def caps(db, ids):
    return dict(db.execute(select(Inventory.id, Inventory.capacity_left)
                           .where(Inventory.id.in_(ids))).all())


def count(db, model, trip_id):
    return db.scalar(select(func.count()).select_from(model).where(model.trip_id == trip_id))


def test_reset_clears_one_trip_and_leaves_the_other(db, now):
    a = trip_with_bookings(db, now)
    b = trip_with_bookings(db, now)  # same flight and hotel, so they share inventory rows
    held_a = held_by(db, a)
    before = caps(db, held_a)
    b_state = {m.__name__: count(db, m, b) for m in (Booking, Receipt, LedgerEntry, TripItem)}
    b_held = held_by(db, b)

    rid, counts = reset.reset(db, a, now)

    assert counts["bookings"] == 2 and counts["units_released"] == sum(held_a.values())
    after = caps(db, held_a)
    assert all(after[i] == before[i] + held_a[i] for i in held_a)
    for m in (Booking, LedgerEntry, TripItem, Preview):
        assert count(db, m, a) == 0
    r = db.get(Receipt, rid)
    assert (r.seq, r.action, r.prev_hash) == (1, "reset_demo_data", rc.genesis_hash(a))
    t = db.get(Trip, a)
    assert t.version == 1 and t.budget_paise == 15_000_000
    assert t.preferences["notes"] == "window seats"

    assert {m.__name__: count(db, m, b) for m in (Booking, Receipt, LedgerEntry, TripItem)} == b_state
    assert held_by(db, b) == b_held
    assert rc.chain_problems(db, b) == []


def test_trip_works_after_reset(db, now):
    a = trip_with_bookings(db, now)
    reset.reset(db, a, now)
    f = search.search_flights(db, origin="BOM", destination="GOI", date="2027-01-20",
                              passengers=2, max_price_rupees=None, sort_by="price", limit=1,
                              now=now)["results"][0]
    rid, _ = confirm_and_book(db, trip_id=a, quote_id=f["quote_id"], now=now)
    assert db.get(Receipt, rid).seq == 2
    assert trips.summary(db, a)["receipt_chain"] == "intact"


def test_reset_releases_only_confirmed_bookings(db, now):
    a = trip_with_bookings(db, now)
    flight_bk = db.scalar(select(Booking.id).where(Booking.trip_id == a, Booking.kind == "flight"))
    p = changes.preview(db, trip_id=a, booking_id=flight_bk, action="cancel", new_quote_id=None,
                        now=now)
    changes.approve(db, trip_id=a, preview_id=p["preview_id"], action="cancel", now=now)
    held = held_by(db, a)  # only the stay now
    before = caps(db, held)
    reset.reset(db, a, now)
    assert all(caps(db, held)[i] == before[i] + held[i] for i in held)


@pytest.mark.parametrize("bad", [
    "all", "*", "%", "", "   ", None, "trp_", "trp_%", "trp_short",
    "trp_AAAAAAAAAAAAAAAAAAAAAA; DROP TABLE trips", ["trp_AAAAAAAAAAAAAAAAAAAAAA"],
])
def test_reset_refuses_anything_but_one_trip_id(db, now, bad):
    a = trip_with_bookings(db, now)
    n_bookings = db.scalar(select(func.count()).select_from(Booking))
    with pytest.raises(DomainError) as e:
        reset.reset(db, bad, now)
    assert "only resets one trip" in e.value.message and "nothing was reset" in e.value.message
    assert db.scalar(select(func.count()).select_from(Booking)) == n_bookings
    assert count(db, Booking, a) == 2


def test_reset_unknown_trip(db, now):
    with pytest.raises(DomainError, match="can't find trip"):
        reset.reset(db, "trp_" + "A" * 22, now)


def test_reset_reply_says_no_other_trip_touched(db, now):
    a = trip_with_bookings(db, now)
    rid, counts = reset.reset(db, a, now)
    out = reset.reply(db, rid, counts)
    assert "No other trip was touched" in out["message"]
    assert list(out)[-3:] == ["changed", "trip_total", "remaining_budget"]
    assert out["trip_total"] == "₹0"


def test_reset_reply_and_refusal_rule_out_resetting_everything(db, now):
    """D29: the reply and the refusal both say plainly that only one trip can be reset."""
    a = trip_with_bookings(db, now)
    rid, counts = reset.reset(db, a, now)
    out = reset.reply(db, rid, counts)
    assert out["scope"] == ("Only this one trip was reset. There is no way to reset all trips "
                            "from here, and other trips are never affected.")
    assert "only this trip was reset" in out["next_step"]
    with pytest.raises(DomainError) as e:
        reset.reset(db, "everything", now)
    assert "There is no way to reset all trips from here." in e.value.message
    assert "reset only their current trip" in e.value.alternatives[0]
