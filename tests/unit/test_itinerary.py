"""D24-D26: depends_on, descendants, refund policy and capacity deltas."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy import select, update

from twostep import confirm_and_book
from receipts.config import IST
from receipts.domain import booking, capacity, itinerary, search, trips
from receipts.domain.policy import refund_for
from receipts.models import Inventory, Receipt, TripItem


def new_trip(db, now):
    rid = trips.create(db, budget_rupees=200000, travellers=2, home_city=None, label=None,
                       preferences=None, now=now)
    return db.get(Receipt, rid).trip_id


def book_first(db, now, trip_id, tool, **kw):
    out = getattr(search, tool)(db, now=now, limit=1, **kw)
    rid, _ = confirm_and_book(db, trip_id=trip_id, quote_id=out["results"][0]["quote_id"], now=now)
    return db.scalar(select(TripItem).where(TripItem.booking_id == db.get(Receipt, rid).booking_id))


def flight(db, now, trip_id, date="2027-01-15"):
    return book_first(db, now, trip_id, "search_flights", origin="BOM", destination="GOI",
                      date=date, passengers=2, max_price_rupees=None, sort_by="price")


def stay(db, now, trip_id, check_in="2027-01-15", check_out="2027-01-18"):
    return book_first(db, now, trip_id, "search_stays", city="GOI", check_in=check_in,
                      check_out=check_out, guests=2, max_price_per_night_rupees=None,
                      min_rating=None, sort_by="price")


def activity(db, now, trip_id, date="2027-01-16"):
    return book_first(db, now, trip_id, "search_activities", city="GOI", date=date,
                      participants=2, category=None, max_price_rupees=None, sort_by="time")


def test_stay_depends_on_flight_and_activity_on_stay(db, now):
    trip_id = new_trip(db, now)
    f = flight(db, now, trip_id)
    s = stay(db, now, trip_id)
    a = activity(db, now, trip_id)
    db.refresh(f), db.refresh(s), db.refresh(a)
    assert f.depends_on is None
    assert s.depends_on == f.id
    assert a.depends_on == s.id
    assert [i.id for i in itinerary.descendants(db, f.id)] == [s.id, a.id]
    assert [i.id for i in itinerary.descendants(db, s.id)] == [a.id]
    assert itinerary.descendants(db, a.id) == []


def test_booking_out_of_order_still_links(db, now):
    trip_id = new_trip(db, now)
    a = activity(db, now, trip_id)
    s = stay(db, now, trip_id)
    f = flight(db, now, trip_id)
    db.refresh(f), db.refresh(s), db.refresh(a)
    assert (s.depends_on, a.depends_on) == (f.id, s.id)


def test_activity_without_stay_depends_on_same_day_flight(db, now):
    trip_id = new_trip(db, now)
    f = flight(db, now, trip_id, date="2027-01-15")
    arrives = f.ends_at.astimezone(IST)
    out = search.search_activities(db, city="GOI", date="2027-01-15", participants=2,
                                   category=None, max_price_rupees=None, sort_by="time",
                                   limit=20, now=now)
    later = [r for r in out["results"]
             if datetime.strptime(r["starts"], "%d %b %Y, %H:%M IST").replace(tzinfo=IST) >= arrives]
    if not later:
        pytest.skip("no activity after this flight lands on that day")
    rid, _ = confirm_and_book(db, trip_id=trip_id, quote_id=later[0]["quote_id"], now=now)
    a = db.scalar(select(TripItem).where(TripItem.booking_id == db.get(Receipt, rid).booking_id))
    assert a.depends_on == f.id


def test_unrelated_city_has_no_parent(db, now):
    trip_id = new_trip(db, now)
    flight(db, now, trip_id)
    other = book_first(db, now, trip_id, "search_stays", city="JAI", check_in="2027-01-15",
                       check_out="2027-01-16", guests=2, max_price_per_night_rupees=None,
                       min_rating=None, sort_by="price")
    assert other.depends_on is None


# --- refund policy (D25) ---------------------------------------------------------------


@pytest.mark.parametrize("hours,percent,paise", [
    (100, 100, 1234500), (48, 100, 1234500), (47, 50, 617200), (1, 50, 617200), (0, 0, 0),
    (-5, 0, 0),
])
def test_refund_policy(hours, percent, paise):
    start = datetime(2027, 1, 15, 12, 0, tzinfo=IST)
    r = refund_for(1234500, start, start - timedelta(hours=hours))
    assert (r.percent, r.paise) == (percent, paise)
    assert r.paise % 100 == 0


# --- capacity deltas (D24) -------------------------------------------------------------


def test_net_cancels_shared_rows():
    assert capacity.net(take=[("a", 2), ("b", 1)], release=[("a", 2), ("c", 1)]) == {"b": 1, "c": -1}


def test_release_never_exceeds_total(db):
    inv = db.scalar(select(Inventory).where(Inventory.kind == "activity").limit(1))
    with pytest.raises(RuntimeError, match="exceed"):
        capacity.apply(db, {inv.id: -1})


def test_take_beyond_capacity_is_sold_out(db):
    inv = db.scalar(select(Inventory).where(Inventory.kind == "activity").limit(1))
    db.execute(update(Inventory).where(Inventory.id == inv.id).values(capacity_left=1))
    with pytest.raises(capacity.SoldOut):
        capacity.apply(db, {inv.id: 2})
