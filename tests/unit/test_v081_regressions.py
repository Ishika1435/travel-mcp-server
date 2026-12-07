"""D53 regressions found in manual customer testing of v0.8.0.

1. Moving a stay to overlapping dates: the customer's own booking hid its own hotel.
2. A false "other bookings or changes were made" warning when booking several items.
3. Quote expiry: step 1 refreshes the quote and asks again; step 2 never books it.
4. Price labels say what they are: per person / per unit / total.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import func, select, update

from receipts.domain import booking, changes, search, trips
from receipts.domain import receipts as rc
from receipts.errors import DomainError
from receipts.models import BookingLine, Inventory, Quote, QuoteLine, Receipt
from twostep import confirm_and_book

CI, CO = "2027-02-10", "2027-02-12"  # inside the legacy window: seeded hotels


def _trip(db, now, budget=500000):
    rid = trips.create(db, budget_rupees=budget, travellers=2, home_city=None, label=None,
                       preferences=None, now=now)
    return db.get(Receipt, rid).trip_id


def _stays(db, now, ci, co, trip_id=None, guests=2):
    return search.search_stays(db, city="Goa", check_in=ci, check_out=co, guests=guests,
                               max_price_per_night_rupees=None, min_rating=None,
                               sort_by="price", limit=20, now=now, trip_id=trip_id)


def test_moving_a_stay_to_overlapping_dates_finds_the_same_hotel(db, now):
    trip_id = _trip(db, now)
    first = _stays(db, now, CI, CO)["results"][0]
    rid, _ = confirm_and_book(db, trip_id=trip_id, quote_id=first["quote_id"], now=now)
    bid = db.get(Receipt, rid).booking_id
    held = db.scalars(select(BookingLine.inventory_id).where(BookingLine.booking_id == bid)).all()
    # The customer took the last room on both nights.
    db.execute(update(Inventory).where(Inventory.id.in_(held)).values(capacity_left=0))
    product = db.scalar(select(Inventory.product_code).where(Inventory.id == held[0]))

    # One night later (11th to 13th) overlaps the night of the 11th.
    plain = _stays(db, now, "2027-02-11", "2027-02-13")
    assert first["hotel"] not in {r["hotel"] for r in plain["results"]}
    for_change = _stays(db, now, "2027-02-11", "2027-02-13", trip_id=trip_id)
    same = [r for r in for_change["results"] if r["hotel"] == first["hotel"]]
    assert same, "the trip's own room must count as free for a change"

    # The new night of the 12th must be free; give it a room if the seed has none.
    night12 = f"ST-{product}-20270212"
    db.execute(update(Inventory).where(Inventory.id == night12)
               .values(capacity_left=func.greatest(Inventory.capacity_left, 1)))
    p = changes.preview(db, trip_id=trip_id, booking_id=bid, action="change",
                        new_quote_id=same[0]["quote_id"], now=now)
    rid2, dup = changes.approve(db, trip_id=trip_id, preview_id=p["preview_id"],
                                action="change", now=now)
    assert dup is False and rc.verify(db, rid2)["valid"]
    left = dict(db.execute(select(Inventory.id, Inventory.capacity_left)
                           .where(Inventory.id.in_(held))).all())
    assert left[f"ST-{product}-20270210"] == 1  # the night of the 10th went back
    assert left[f"ST-{product}-20270211"] == 0  # the 11th: released and taken again
    db.rollback()


def test_a_plain_booking_of_the_held_room_is_still_refused(db, now):
    trip_id = _trip(db, now)
    first = _stays(db, now, CI, CO)["results"][0]
    confirm_and_book(db, trip_id=trip_id, quote_id=first["quote_id"], now=now)
    again = [r for r in _stays(db, now, CI, CO, trip_id=trip_id)["results"]
             if r["hotel"] == first["hotel"]]
    with pytest.raises(DomainError, match="already has"):
        confirm_and_book(db, trip_id=trip_id, quote_id=again[0]["quote_id"], now=now)
    db.rollback()


def _flights(db, now, date="2027-02-10"):
    return search.search_flights(db, origin="DEL", destination="BOM", date=date, passengers=1,
                                 max_price_rupees=None, sort_by="price", limit=5,
                                 now=now)["results"]


def test_no_false_warning_when_the_user_books_several_items(db, now):
    trip_id = _trip(db, now)
    f = _flights(db, now)
    s = _stays(db, now, CI, CO)["results"][0]
    cf = booking.request_confirmation(db, trip_id=trip_id, quote_id=f[0]["quote_id"], now=now)
    cs = booking.request_confirmation(db, trip_id=trip_id, quote_id=s["quote_id"], now=now)
    booking.book(db, trip_id=trip_id, quote_id=f[0]["quote_id"],
                 confirmation_id=cf["confirmation_id"], now=now)
    rs, _ = booking.book(db, trip_id=trip_id, quote_id=s["quote_id"],
                         confirmation_id=cs["confirmation_id"], now=now)
    out = booking.reply(db, rs, False)
    assert "since_confirmation" not in out and "trip_total_note" in out
    db.rollback()


def test_warning_still_shown_when_a_cancellation_happened_in_between(db, now):
    trip_id = _trip(db, now)
    f = _flights(db, now)
    s = _stays(db, now, CI, CO)["results"][0]
    rf, _ = confirm_and_book(db, trip_id=trip_id, quote_id=f[0]["quote_id"], now=now)
    cs = booking.request_confirmation(db, trip_id=trip_id, quote_id=s["quote_id"], now=now)
    p = changes.preview(db, trip_id=trip_id, booking_id=db.get(Receipt, rf).booking_id,
                        action="cancel", new_quote_id=None, now=now)
    changes.approve(db, trip_id=trip_id, preview_id=p["preview_id"], action="cancel", now=now)
    rs, _ = booking.book(db, trip_id=trip_id, quote_id=s["quote_id"],
                         confirmation_id=cs["confirmation_id"], now=now)
    out = booking.reply(db, rs, False)
    assert "a change or cancellation" in out["since_confirmation"]
    db.rollback()


def test_expired_quote_is_refreshed_in_step_one_and_booked_only_after_a_new_yes(db, now):
    trip_id = _trip(db, now)
    q = _flights(db, now)[0]
    later = now + timedelta(minutes=20)
    step1 = booking.request_confirmation(db, trip_id=trip_id, quote_id=q["quote_id"], now=later)
    r = step1["quote_refreshed"]
    assert r["old_quote_id"] == q["quote_id"] and r["price_changed"] is False
    assert "confirm again" in step1["refresh_note"]
    new_id = step1["quote_id"]
    assert db.get(Quote, new_id).expires_at == later + timedelta(minutes=15)
    with pytest.raises(DomainError, match="expired"):  # the old quote never books
        booking.book(db, trip_id=trip_id, quote_id=q["quote_id"],
                     confirmation_id=step1["confirmation_id"], now=later)
    rid, dup = booking.book(db, trip_id=trip_id, quote_id=new_id,
                            confirmation_id=step1["confirmation_id"], now=later)
    assert dup is False and rc.verify(db, rid)["valid"]
    db.rollback()


def test_refresh_reports_a_changed_price(db, now):
    trip_id = _trip(db, now)
    q = _flights(db, now)[0]
    inv = db.scalar(select(Inventory).join(QuoteLine, Inventory.id == QuoteLine.inventory_id)
                    .where(QuoteLine.quote_id == q["quote_id"]))
    inv.price_paise += 50000
    db.flush()
    step1 = booking.request_confirmation(db, trip_id=trip_id, quote_id=q["quote_id"],
                                         now=now + timedelta(minutes=20))
    assert step1["quote_refreshed"]["price_changed"] is True
    assert "The price changed" in step1["refresh_note"]
    db.rollback()


def test_price_labels_say_what_they_are(db, now):
    f = search.search_flights(db, origin="DEL", destination="BOM", date="2027-02-10",
                              passengers=2, max_price_rupees=None, sort_by="price", limit=1,
                              now=now)["results"][0]
    assert f["price_basis"].endswith("each)") and "total for 2 passengers" in f["price_basis"]
    s = _stays(db, now, CI, CO, guests=3)["results"][0]
    assert "total for 2 night(s)" in s["price_basis"] and "per night" in s["price_basis"]
    from receipts import brief
    table = brief.search({"ok": True, "kind": "flights", "count": 1, "results": [f],
                          "query": {}})["summary"]
    assert "Per person" in table and "Total" in table
    db.rollback()
