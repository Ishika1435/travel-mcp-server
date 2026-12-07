"""D40: cancellation terms, the two-step book_item, and the 60-minute regret window.

A confirmation is bound to its trip, quote and the price and terms shown, not to the trip
version, so several can be open at once."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy import func, select, update

from receipts.config import IST
from receipts.domain import booking, changes, disruptions, regret, search, trips
from receipts.domain import receipts as rc
from receipts.domain.formatting import inr, ist
from receipts.domain.receipt_text import receipt_text
from receipts.errors import DomainError
from receipts.models import (
    Booking, Inventory, LedgerEntry, Preview, Quote, QuoteLine, Receipt, Trip,
)
from twostep import confirm_and_book

NEAR = "2026-12-01"  # inside 48 hours of the test clock (30 Nov 2026, 10:00 IST)
FAR = "2027-01-15"
ROUTES = [("BOM", "DEL"), ("DEL", "BOM"), ("BOM", "GOI"), ("GOI", "BOM"), ("DEL", "BLR"),
          ("BLR", "DEL")]


def new_trip(db, now, budget=500000):
    rid = trips.create(db, budget_rupees=budget, travellers=1, home_city="Mumbai",
                       label="D40 test", preferences=None, now=now)
    return db.get(Receipt, rid).trip_id


def flights(db, now, date=NEAR, origin="BOM", dest="DEL"):
    return search.search_flights(db, origin=origin, destination=dest, date=date, passengers=1,
                                 max_price_rupees=None, sort_by="departure", limit=10,
                                 now=now)["results"]


def same_flight(db, now, title, date=NEAR, origin="BOM", dest="DEL"):
    return next(r for r in flights(db, now, date, origin, dest) if r["flight"] == title)


def book(db, now, trip_id, quote_id) -> str:
    rid, _ = confirm_and_book(db, trip_id=trip_id, quote_id=quote_id, now=now)
    return db.get(Receipt, rid).booking_id


def preview(db, now, trip_id, booking_id, action="cancel", new_quote_id=None):
    out = changes.preview(db, trip_id=trip_id, booking_id=booking_id, action=action,
                          new_quote_id=new_quote_id, now=now)
    out["_payload"] = db.get(Preview, out["preview_id"]).payload
    return out


def approve(db, now, trip_id, p, action="cancel"):
    rid, _ = changes.approve(db, trip_id=trip_id, preview_id=p["preview_id"], action=action,
                             now=now)
    return rid


def starts_of(db, quote_id) -> datetime:
    return db.scalar(select(func.min(Inventory.starts_at))
                     .join(QuoteLine, QuoteLine.inventory_id == Inventory.id)
                     .where(QuoteLine.quote_id == quote_id))


def all_valid(db, trip_id):
    for rid in db.scalars(select(Receipt.id).where(Receipt.trip_id == trip_id)):
        assert rc.verify(db, rid)["valid"], rid


# --- terms in search results -------------------------------------------------------


def test_search_results_carry_compact_terms(db, now):
    far = flights(db, now, FAR)[0]
    start = starts_of(db, far["quote_id"])
    assert far["free_cancellation_until"] == ist(start - timedelta(hours=48))
    assert far["refund_if_cancelled_now"].endswith("(100%)")

    out = search.search_flights(db, origin="BOM", destination="DEL", date=NEAR, passengers=1,
                                max_price_rupees=None, sort_by="price", limit=3, now=now)
    near = out["results"][0]
    assert near["free_cancellation_until"] == ist(now + timedelta(minutes=60))
    assert near["refund_if_cancelled_now"].endswith("(100%)")
    assert "regret window" in out["cancellation_note"]
    for kind, res in (
        ("stays", search.search_stays(db, city="Goa", check_in=NEAR, check_out="2026-12-03",
                                      guests=2, max_price_per_night_rupees=None,
                                      min_rating=None, sort_by="price", limit=2, now=now)),
        ("activities", search.search_activities(db, city="Goa", date=NEAR, participants=1,
                                                category=None, max_price_rupees=None,
                                                sort_by="time", limit=2, now=now)),
    ):
        assert {"free_cancellation_until", "refund_if_cancelled_now"} <= set(res["results"][0]), kind


# --- the two-step book_item --------------------------------------------------------


def test_step_one_books_nothing(db, now):
    trip_id = new_trip(db, now)
    q = flights(db, now)[0]
    inv_id = db.scalar(select(QuoteLine.inventory_id).where(QuoteLine.quote_id == q["quote_id"]))
    seats = db.scalar(select(Inventory.capacity_left).where(Inventory.id == inv_id))

    first = booking.request_confirmation(db, trip_id=trip_id, quote_id=q["quote_id"], now=now)

    assert first["ok"] and first["status"] == "awaiting_confirmation"
    assert first["needs_confirmation"] is True and first["booked"] is False
    assert first["confirmation_id"].startswith("cf_")
    assert first["details"]["price"] == q["quoted_price"]
    terms = first["cancellation"]
    assert set(terms) == {"free_cancellation_until", "refund_if_cancelled_now", "basis",
                          "regret_window", "after_that", "starts_within_48_hours", "policy"}
    assert terms["starts_within_48_hours"] is True
    assert terms["basis"].startswith("regret window") and "3 of 3" in terms["regret_window"]
    assert first["changed"].startswith("Nothing")
    assert db.scalar(select(func.count()).select_from(Booking)
                     .where(Booking.trip_id == trip_id)) == 0
    assert db.scalar(select(func.count()).select_from(LedgerEntry)
                     .where(LedgerEntry.trip_id == trip_id)) == 0
    assert db.get(Trip, trip_id).version == 1
    assert db.scalar(select(Inventory.capacity_left).where(Inventory.id == inv_id)) == seats


def test_step_two_books_and_the_receipt_records_terms_and_confirmation(db, now):
    trip_id = new_trip(db, now)
    q = flights(db, now)[0]
    first = booking.request_confirmation(db, trip_id=trip_id, quote_id=q["quote_id"], now=now)
    later = now + timedelta(minutes=2)
    rid, dup = booking.book(db, trip_id=trip_id, quote_id=q["quote_id"],
                            confirmation_id=first["confirmation_id"], now=later)
    assert dup is False
    body = db.get(Receipt, rid).payload
    conf = body["confirmation"]
    assert conf["confirmed"] is True and conf["confirmation_id"] == first["confirmation_id"]
    assert conf["terms_shown"] == first["cancellation"]
    assert conf["terms_shown_at"] == rc.iso(now) and conf["confirmed_at"] == rc.iso(later)
    assert "not that the user said yes" in conf["what_this_proves"]
    assert body["cancellation"]["free_cancellation_until"] == ist(later + timedelta(minutes=60))
    assert rc.verify(db, rid)["valid"]

    out = booking.reply(db, rid, False)
    assert out["cancellation"] == body["cancellation"]
    assert out["confirmation"]["confirmed"] is True
    assert out["next_step"].startswith("Tell the user the cancellation terms")
    text = receipt_text(db, rid)
    assert "Free cancellation until:" in text and "Regret window:" in text
    assert "Confirmed: details and terms returned at" in text
    assert "not that the user said yes" in text


def test_confirmation_is_single_use_and_bound_to_quote_and_trip(db, now):
    trip_id, other_trip = new_trip(db, now), new_trip(db, now)
    q, q2 = flights(db, now)[:2]
    with pytest.raises(DomainError, match="needs the user's confirmation"):
        booking.book(db, trip_id=trip_id, quote_id=q["quote_id"], confirmation_id=None, now=now)
    cf = booking.request_confirmation(db, trip_id=trip_id, quote_id=q["quote_id"],
                                      now=now)["confirmation_id"]
    with pytest.raises(DomainError, match="is for quote"):
        booking.book(db, trip_id=trip_id, quote_id=q2["quote_id"], confirmation_id=cf, now=now)
    with pytest.raises(DomainError, match="can't find confirmation"):
        booking.book(db, trip_id=other_trip, quote_id=q["quote_id"], confirmation_id=cf, now=now)

    rid, dup = booking.book(db, trip_id=trip_id, quote_id=q["quote_id"], confirmation_id=cf,
                            now=now)
    rid2, dup2 = booking.book(db, trip_id=trip_id, quote_id=q["quote_id"], confirmation_id=cf,
                              now=now)
    assert (dup, dup2, rid2) == (False, True, rid)
    again = booking.request_confirmation(db, trip_id=trip_id, quote_id=q["quote_id"], now=now)
    assert again == {"duplicate_receipt_id": rid}


def stay_quote(db, now, city="Mumbai", check_in=NEAR, check_out="2026-12-03"):
    return search.search_stays(db, city=city, check_in=check_in, check_out=check_out, guests=1,
                               max_price_per_night_rupees=None, min_rating=None,
                               sort_by="price", limit=3, now=now)["results"][0]


def confirm(db, now, trip_id, quote_id):
    return booking.request_confirmation(db, trip_id=trip_id, quote_id=quote_id, now=now)


def test_flight_and_hotel_confirmed_together_then_both_booked(db, now):
    """Several confirmations open at once; each books with the trip total of the moment."""
    f, s = flights(db, now)[0], stay_quote(db, now)
    f_price = db.scalar(select(Quote.price_paise).where(Quote.id == f["quote_id"]))
    s_price = db.scalar(select(Quote.price_paise).where(Quote.id == s["quote_id"]))
    # The budget covers either one alone, not both: D22 still warns at booking time.
    trip_id = new_trip(db, now, budget=(max(f_price, s_price) + 100) // 100)
    cf = confirm(db, now, trip_id, f["quote_id"])
    cs = confirm(db, now, trip_id, s["quote_id"])
    assert "budget_warning" not in cf and "budget_warning" not in cs

    t = now + timedelta(minutes=1)
    rf, dup_f = booking.book(db, trip_id=trip_id, quote_id=f["quote_id"],
                             confirmation_id=cf["confirmation_id"], now=t)
    rs, dup_s = booking.book(db, trip_id=trip_id, quote_id=s["quote_id"],
                             confirmation_id=cs["confirmation_id"], now=t)
    assert (dup_f, dup_s) == (False, False)
    assert db.get(Trip, trip_id).version == 3
    out = booking.reply(db, rs, False)
    assert out["trip_total"] == inr(f_price + s_price)
    assert "over" in out["budget_warning"]
    # D53 regression: the user confirmed both, so no "other bookings were made" warning;
    # a plain note explains the total instead.
    assert "since_confirmation" not in out
    assert "includes the other bookings confirmed" in out["trip_total_note"]
    assert "since_confirmation" not in booking.reply(db, rf, False)
    body = db.get(Receipt, rs).payload
    assert body["confirmation"]["trip_total_after_shown_paise"] == s_price
    assert body["totals"]["net_paise"] == f_price + s_price
    all_valid(db, trip_id)


def test_booking_or_cancelling_something_else_does_not_invalidate_a_confirmation(db, now):
    trip_id = new_trip(db, now)
    a = flights(db, now)[0]
    b = flights(db, now, origin="DEL", dest="BOM")[0]
    ca = confirm(db, now, trip_id, a["quote_id"])
    bid = book(db, now, trip_id, b["quote_id"])                      # another booking
    t = now + timedelta(minutes=3)
    approve(db, t, trip_id, preview(db, t, trip_id, bid))            # and a cancellation
    rid, dup = booking.book(db, trip_id=trip_id, quote_id=a["quote_id"],
                            confirmation_id=ca["confirmation_id"], now=t)
    assert dup is False and db.get(Receipt, rid).action == "book"
    all_valid(db, trip_id)


def test_a_changed_price_invalidates_the_confirmation(db, now):
    trip_id = new_trip(db, now)
    q = flights(db, now)[0]
    c = confirm(db, now, trip_id, q["quote_id"])
    db.execute(update(Quote).where(Quote.id == q["quote_id"])
               .values(price_paise=Quote.price_paise + 50000))
    with pytest.raises(DomainError, match="The price changed since it was shown") as e:
        booking.book(db, trip_id=trip_id, quote_id=q["quote_id"],
                     confirmation_id=c["confirmation_id"], now=now)
    assert "Nothing was booked" in e.value.message
    assert db.scalar(select(func.count()).select_from(Booking)
                     .where(Booking.trip_id == trip_id)) == 0


def test_changed_terms_invalidate_the_confirmation(db, now):
    """Shown with the regret window; by booking time this flight was already cancelled under
    the window on this trip, so the window is no longer offered."""
    trip_id = new_trip(db, now)
    first = flights(db, now)[0]
    second = same_flight(db, now, first["flight"])                   # same flight, new quote
    c2 = confirm(db, now, trip_id, second["quote_id"])
    assert c2["cancellation"]["basis"].startswith("regret window")
    bid = book(db, now, trip_id, first["quote_id"])
    t = now + timedelta(minutes=2)
    approve(db, t, trip_id, preview(db, t, trip_id, bid))            # regret-window cancel
    with pytest.raises(DomainError, match="cancellation terms changed") as e:
        booking.book(db, trip_id=trip_id, quote_id=second["quote_id"],
                     confirmation_id=c2["confirmation_id"], now=t)
    assert "regret window offered: True then, False now" in e.value.message
    fresh = confirm(db, t, trip_id, second["quote_id"])
    assert fresh["cancellation"]["regret_window"].startswith("Not offered")


def test_a_sold_out_item_invalidates_the_confirmation(db, now):
    trip_id = new_trip(db, now)
    q = flights(db, now)[0]
    c = confirm(db, now, trip_id, q["quote_id"])
    inv_id = db.scalar(select(QuoteLine.inventory_id).where(QuoteLine.quote_id == q["quote_id"]))
    db.execute(update(Inventory).where(Inventory.id == inv_id).values(capacity_left=0))
    with pytest.raises(DomainError, match="Sold out"):
        booking.book(db, trip_id=trip_id, quote_id=q["quote_id"],
                     confirmation_id=c["confirmation_id"], now=now)


def test_the_clock_alone_does_not_invalidate_a_confirmation(db, now):
    """'Free until' moves with the clock; that is not a change of terms."""
    trip_id = new_trip(db, now)
    q = flights(db, now)[0]
    c = confirm(db, now, trip_id, q["quote_id"])
    t = now + timedelta(minutes=10)
    rid, _ = booking.book(db, trip_id=trip_id, quote_id=q["quote_id"],
                          confirmation_id=c["confirmation_id"], now=t)
    body = db.get(Receipt, rid).payload
    assert body["cancellation"]["free_cancellation_until"] == ist(t + timedelta(minutes=60))
    assert body["confirmation"]["terms_shown"]["free_cancellation_until"] == \
        ist(now + timedelta(minutes=60))


def test_summary_basis_reads_as_if_cancelled_now(db, now):
    trip_id = new_trip(db, now)
    bid = book(db, now, trip_id, flights(db, now)[0]["quote_id"])
    item = next(i for i in trips.summary(db, trip_id, now + timedelta(minutes=5))["items"]
                if i["booking_id"] == bid)
    assert item["cancellation"]["basis"].startswith(
        "If cancelled now: 5 minutes after booking, within the 60-minute regret window")


def test_confirmation_expires(db, now):
    trip_id = new_trip(db, now)
    q = flights(db, now)[0]
    cf = booking.request_confirmation(db, trip_id=trip_id, quote_id=q["quote_id"],
                                      now=now)["confirmation_id"]
    db.execute(update(Preview).where(Preview.id == cf)
               .values(expires_at=now + timedelta(minutes=1)))
    with pytest.raises(DomainError, match="expired"):
        booking.book(db, trip_id=trip_id, quote_id=q["quote_id"], confirmation_id=cf,
                     now=now + timedelta(minutes=2))


def test_change_and_cancel_refuse_a_confirmation_id(db, now):
    trip_id = new_trip(db, now)
    q = flights(db, now)[0]
    cf = booking.request_confirmation(db, trip_id=trip_id, quote_id=q["quote_id"],
                                      now=now)["confirmation_id"]
    for action in ("change", "cancel"):
        with pytest.raises(DomainError, match="booking confirmation"):
            changes.approve(db, trip_id=trip_id, preview_id=cf, action=action, now=now)


# --- the regret window -------------------------------------------------------------


def test_window_boundaries_59_and_61_minutes(db, now):
    trip_id = new_trip(db, now)
    bid = book(db, now, trip_id, flights(db, now)[0]["quote_id"])
    p59 = preview(db, now + timedelta(minutes=59), trip_id, bid)
    assert p59["_payload"]["refund_basis"]["type"] == "regret_window"
    assert p59["_payload"]["refund_percent"] == 100
    assert "regret window" in p59["refund_basis"]
    assert p59["preview_expires_at"] == ist(now + timedelta(minutes=60))  # capped at the window
    p61 = preview(db, now + timedelta(minutes=61), trip_id, bid)
    assert p61["_payload"]["refund_basis"]["type"] == "policy"
    assert p61["_payload"]["refund_percent"] == 50


def test_cancel_inside_the_window_states_the_basis_and_old_receipts_verify(db, now):
    trip_id = new_trip(db, now)
    bid = book(db, now, trip_id, flights(db, now)[0]["quote_id"])
    t = now + timedelta(minutes=20)
    rid = approve(db, t, trip_id, preview(db, t, trip_id, bid))
    assert db.get(Receipt, rid).payload["refund_basis"]["type"] == "regret_window"
    assert "Refund basis: 20 minutes after booking, within the 60-minute regret window" \
        in receipt_text(db, rid)
    assert regret.used(db, trip_id) == 1
    all_valid(db, trip_id)


def test_a_started_item_gets_nothing_even_inside_the_window(db, now):
    trip_id = new_trip(db, now)
    first = flights(db, now)[0]
    start = starts_of(db, first["quote_id"])
    t0 = start - timedelta(minutes=30)
    q = same_flight(db, t0, first["flight"])
    bid = book(db, t0, trip_id, q["quote_id"])
    p = preview(db, start + timedelta(minutes=1), trip_id, bid)
    assert p["_payload"]["refund_paise"] == 0


def test_more_than_48_hours_out_uses_the_policy_not_a_regret_refund(db, now):
    trip_id = new_trip(db, now)
    bid = book(db, now, trip_id, flights(db, now, FAR)[0]["quote_id"])
    t = now + timedelta(minutes=5)
    p = preview(db, t, trip_id, bid)
    assert p["_payload"]["refund_basis"]["type"] == "policy"
    assert p["_payload"]["refund_percent"] == 100
    approve(db, t, trip_id, p)
    assert regret.used(db, trip_id) == 0


def test_a_booking_made_by_a_change_gets_no_new_window(db, now):
    trip_id = new_trip(db, now)
    r0, r1 = flights(db, now)[:2]
    bid = book(db, now, trip_id, r0["quote_id"])
    t = now + timedelta(minutes=10)
    new_q = same_flight(db, t, r1["flight"])
    p = preview(db, t, trip_id, bid, action="change", new_quote_id=new_q["quote_id"])
    assert p["_payload"]["refund_basis"]["type"] == "regret_window"  # the old booking
    rid = approve(db, t, trip_id, p, action="change")
    new_bid = db.get(Receipt, rid).booking_id

    t2 = now + timedelta(minutes=20)
    p2 = preview(db, t2, trip_id, new_bid)
    assert p2["_payload"]["refund_basis"]["type"] == "policy"
    assert p2["_payload"]["refund_percent"] == 50
    assert "change_booking" in regret.for_booking(db, db.get(Booking, new_bid)).note
    item = next(i for i in trips.summary(db, trip_id, t2)["items"] if i["booking_id"] == new_bid)
    assert "change_booking" in item["cancellation"]["regret_window"]
    all_valid(db, trip_id)


def test_once_per_item_per_trip(db, now):
    trip_id = new_trip(db, now)
    r0 = flights(db, now)[0]
    bid = book(db, now, trip_id, r0["quote_id"])
    t = now + timedelta(minutes=5)
    approve(db, t, trip_id, preview(db, t, trip_id, bid))

    t2 = now + timedelta(minutes=10)
    again = same_flight(db, t2, r0["flight"])
    first = booking.request_confirmation(db, trip_id=trip_id, quote_id=again["quote_id"], now=t2)
    assert first["cancellation"]["regret_window"].startswith(
        "Not offered: this item was already cancelled under the regret window")
    assert first["cancellation"]["refund_if_cancelled_now"].endswith("(50%)")
    rid, _ = booking.book(db, trip_id=trip_id, quote_id=again["quote_id"],
                          confirmation_id=first["confirmation_id"], now=t2)
    p = preview(db, now + timedelta(minutes=15), trip_id, db.get(Receipt, rid).booking_id)
    assert p["_payload"]["refund_basis"]["type"] == "policy"


def test_at_most_three_per_trip(db, now):
    trip_id = new_trip(db, now)
    picked = []
    for o, d in ROUTES:
        res = flights(db, now, origin=o, dest=d)
        if res:
            picked.append((o, d, res[0]["flight"]))
    assert len(picked) >= 4, picked

    for i, (o, d, title) in enumerate(picked[:3]):
        t = now + timedelta(minutes=i * 2)
        bid = book(db, t, trip_id, same_flight(db, t, title, origin=o, dest=d)["quote_id"])
        p = preview(db, t, trip_id, bid)
        assert p["_payload"]["refund_basis"]["type"] == "regret_window", i
        approve(db, t, trip_id, p)
    assert regret.used(db, trip_id) == 3

    o, d, title = picked[3]
    t = now + timedelta(minutes=10)
    q = same_flight(db, t, title, origin=o, dest=d)
    first = booking.request_confirmation(db, trip_id=trip_id, quote_id=q["quote_id"], now=t)
    assert "used all 3 regret-window refunds" in first["cancellation"]["regret_window"]
    rid, _ = booking.book(db, trip_id=trip_id, quote_id=q["quote_id"],
                          confirmation_id=first["confirmation_id"], now=t)
    p = preview(db, t, trip_id, db.get(Receipt, rid).booking_id)
    assert p["_payload"]["refund_basis"]["type"] == "policy"
    assert p["_payload"]["refund_percent"] == 50


def test_disruption_rules_come_before_the_regret_window(db, now):
    trip_id = new_trip(db, now)
    bid = book(db, now, trip_id, flights(db, now)[0]["quote_id"])
    disruptions.break_trip(db, trip_id=trip_id, booking_id=bid, kind="flight_cancelled",
                           delay_hours=None, now=now + timedelta(minutes=1))
    t = now + timedelta(minutes=2)
    p = preview(db, t, trip_id, bid)
    assert p["_payload"]["refund_basis"]["type"] == "provider_disruption"
    approve(db, t, trip_id, p)
    assert regret.used(db, trip_id) == 0


def test_a_short_delay_still_gets_the_regret_window(db, now):
    trip_id = new_trip(db, now)
    bid = book(db, now, trip_id, flights(db, now)[0]["quote_id"])
    _, _ = disruptions.break_trip(db, trip_id=trip_id, booking_id=bid, kind="flight_delayed",
                                  delay_hours=1, now=now + timedelta(minutes=1))
    p = preview(db, now + timedelta(minutes=2), trip_id, bid)
    basis = p["_payload"]["refund_basis"]
    assert basis["type"] == "regret_window" and basis["disruption_id"].startswith("dr_")
    assert p["_payload"]["refund_percent"] == 100


def test_summary_shows_terms_for_active_bookings_only(db, now):
    trip_id = new_trip(db, now)
    a, b = flights(db, now)[:2]
    bid_a = book(db, now, trip_id, a["quote_id"])
    bid_b = book(db, now, trip_id, b["quote_id"])
    approve(db, now, trip_id, preview(db, now, trip_id, bid_b))
    items = {i["booking_id"]: i for i in trips.summary(db, trip_id, now)["items"]}
    terms = items[bid_a]["cancellation"]
    assert terms["free_cancellation_until"] == ist(now + timedelta(minutes=60))
    assert terms["refund_if_cancelled_now"].endswith("(100%)")
    assert "2 of 3" in terms["regret_window"]
    assert "cancellation" not in items[bid_b]
    later = {i["booking_id"]: i for i in trips.summary(
        db, trip_id, now + timedelta(minutes=61))["items"]}
    assert later[bid_a]["cancellation"]["free_cancellation_until"] is None
    assert later[bid_a]["cancellation"]["refund_if_cancelled_now"].endswith("(50%)")
    assert "ended" in later[bid_a]["cancellation"]["regret_window"]


def test_terms_shown_match_terms_booked_when_nothing_changed(db, now):
    trip_id = new_trip(db, now)
    q = flights(db, now, FAR)[0]
    first = booking.request_confirmation(db, trip_id=trip_id, quote_id=q["quote_id"], now=now)
    rid, _ = booking.book(db, trip_id=trip_id, quote_id=q["quote_id"],
                          confirmation_id=first["confirmation_id"], now=now)
    assert db.get(Receipt, rid).payload["cancellation"] == first["cancellation"]
    assert first["cancellation"]["basis"] == "standard 48-hour policy"
    assert datetime.strptime(first["cancellation"]["free_cancellation_until"],
                             "%d %b %Y, %H:%M IST").replace(tzinfo=IST) > now
