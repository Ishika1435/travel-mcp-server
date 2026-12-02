"""S4: preview-then-approve, change ledger and capacity, refunds (D23-D25)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import func, select, update

from twostep import confirm_and_book
from receipts.domain import booking, changes, search, trips
from receipts.domain import receipts as rc
from receipts.domain.ledger import totals
from receipts.errors import DomainError
from receipts.models import (
    Booking, BookingLine, Inventory, LedgerEntry, Preview, Receipt, Trip, TripItem,
)


def new_trip(db, now, budget=200000):
    rid = trips.create(db, budget_rupees=budget, travellers=2, home_city=None, label=None,
                       preferences=None, now=now)
    return db.get(Receipt, rid).trip_id


def flights(db, now, date="2027-01-15"):
    return search.search_flights(db, origin="BOM", destination="GOI", date=date, passengers=2,
                                 max_price_rupees=None, sort_by="price", limit=4,
                                 now=now)["results"]


def book(db, now, trip_id, quote_id):
    rid, _ = confirm_and_book(db, trip_id=trip_id, quote_id=quote_id, now=now)
    return db.get(Receipt, rid).booking_id


def booked_flight(db, now, budget=200000):
    trip_id = new_trip(db, now, budget)
    opts = flights(db, now)
    return trip_id, book(db, now, trip_id, opts[0]["quote_id"]), opts


def lines(db, booking_id):
    return {l.inventory_id: l.units for l in db.scalars(
        select(BookingLine).where(BookingLine.booking_id == booking_id))}


def cap(db, inv_id):
    return db.scalar(select(Inventory.capacity_left).where(Inventory.id == inv_id))


def preview(db, now, trip_id, booking_id, action="cancel", new_quote_id=None):
    return changes.preview(db, trip_id=trip_id, booking_id=booking_id, action=action,
                           new_quote_id=new_quote_id, now=now)


def approve(db, now, trip_id, preview_id, action="cancel"):
    rid, dup = changes.approve(db, trip_id=trip_id, preview_id=preview_id, action=action, now=now)
    return rid, dup


# --- preview ---------------------------------------------------------------------


def test_preview_writes_only_the_preview(db, now):
    trip_id, bk, _ = booked_flight(db, now)
    version = db.get(Trip, trip_id).version
    entries = db.scalar(select(func.count()).select_from(LedgerEntry)
                        .where(LedgerEntry.trip_id == trip_id))
    inv = next(iter(lines(db, bk)))
    before = cap(db, inv)
    out = preview(db, now, trip_id, bk)
    assert out["ok"] and out["preview_id"].startswith("pv_")
    assert db.get(Trip, trip_id).version == version
    assert db.scalar(select(func.count()).select_from(LedgerEntry)
                     .where(LedgerEntry.trip_id == trip_id)) == entries
    assert cap(db, inv) == before
    assert "48 hours" in out["policy"] and out["changed"] == "Nothing yet: this is a preview."
    assert "cancel_booking" in out["next_step"] and out["preview_id"] in out["next_step"]
    assert "ask for a clear yes" in out["next_step"]
    assert list(out)[-3:] == ["changed", "trip_total", "remaining_budget"]
    assert db.get(Preview, out["preview_id"]).trip_version == version


@pytest.mark.parametrize("kw,needle", [
    (dict(action="delete"), "action"),
    (dict(booking_id="bk_nope"), "has no booking"),
    (dict(action="change"), "need new_quote_id"),
])
def test_preview_input_errors(db, now, kw, needle):
    trip_id, bk, _ = booked_flight(db, now)
    args = dict(trip_id=trip_id, booking_id=bk, action="cancel", new_quote_id=None, now=now)
    args.update(kw)
    with pytest.raises(DomainError) as e:
        changes.preview(db, **args)
    assert needle in e.value.message and len(e.value.alternatives) == 2


def test_change_must_keep_kind_and_differ(db, now):
    trip_id, bk, opts = booked_flight(db, now)
    stay = search.search_stays(db, city="GOI", check_in="2027-01-15", check_out="2027-01-16",
                               guests=2, max_price_per_night_rupees=None, min_rating=None,
                               sort_by="price", limit=1, now=now)["results"][0]
    with pytest.raises(DomainError, match="same kind"):
        preview(db, now, trip_id, bk, "change", stay["quote_id"])
    with pytest.raises(DomainError, match="already uses"):
        preview(db, now, trip_id, bk, "change", opts[0]["quote_id"])


# --- cancel ---------------------------------------------------------------------


def test_cancel_refunds_in_full_and_frees_seats(db, now):
    trip_id, bk, opts = booked_flight(db, now)
    inv, units = next(iter(lines(db, bk).items()))
    held = cap(db, inv)
    p = preview(db, now, trip_id, bk)
    rid, dup = approve(db, now, trip_id, p["preview_id"])
    assert dup is False
    assert cap(db, inv) == held + units
    assert db.get(Booking, bk).status == "cancelled"
    assert db.scalar(select(TripItem.status).where(TripItem.booking_id == bk)) == "cancelled"
    t = totals(db, trip_id)
    assert t.refunded_paise == t.charged_paise and t.net_paise == 0
    r = db.get(Receipt, rid)
    assert r.action == "cancel" and r.seq == 3
    assert rc.verify(db, rid)["valid"] is True
    out = changes.reply(db, rid, dup)
    assert out["refund"] == opts[0]["quoted_price"]
    assert f"receipt #3" in out["receipt_line"]
    assert list(out)[-3:] == ["changed", "trip_total", "remaining_budget"]
    assert out["trip_total"] == "₹0"


def test_cancel_within_48_hours_refunds_half(db, now):
    trip_id, bk, _ = booked_flight(db, now)
    starts = db.scalar(select(TripItem.starts_at).where(TripItem.booking_id == bk))
    late = starts - timedelta(hours=24)
    p = changes.preview(db, trip_id=trip_id, booking_id=bk, action="cancel", new_quote_id=None,
                        now=late)
    total = db.get(Booking, bk).total_paise
    assert "50%" in p["refund_reason"]
    rid, _ = approve(db, late, trip_id, p["preview_id"])
    refund = db.scalar(select(LedgerEntry.amount_paise).where(
        LedgerEntry.receipt_id == rid, LedgerEntry.entry_type == "refund"))
    assert refund == (total // 2) // 100 * 100


def test_double_approve_returns_original_receipt(db, now):
    trip_id, bk, _ = booked_flight(db, now)
    p = preview(db, now, trip_id, bk)
    rid1, dup1 = approve(db, now, trip_id, p["preview_id"])
    rid2, dup2 = approve(db, now, trip_id, p["preview_id"])
    assert (dup1, dup2) == (False, True) and rid1 == rid2
    assert db.scalar(select(func.count()).select_from(LedgerEntry).where(
        LedgerEntry.trip_id == trip_id, LedgerEntry.entry_type == "refund")) == 1
    assert "already approved" in changes.reply(db, rid2, dup2)["message"]


def test_stale_preview_is_rejected_and_changes_nothing(db, now):
    trip_id, bk, opts = booked_flight(db, now)
    p = preview(db, now, trip_id, bk)
    # Another write to the trip bumps its version.
    stay = search.search_stays(db, city="GOI", check_in="2027-01-15", check_out="2027-01-17",
                               guests=2, max_price_per_night_rupees=None, min_rating=None,
                               sort_by="price", limit=1, now=now)["results"][0]
    book(db, now, trip_id, stay["quote_id"])
    with pytest.raises(DomainError) as e:
        approve(db, now, trip_id, p["preview_id"])
    assert "out of date" in e.value.message and "Nothing was changed" in e.value.message
    assert db.get(Booking, bk).status == "confirmed"
    assert db.get(Preview, p["preview_id"]).consumed_at is None


def test_second_of_two_previews_goes_stale(db, now):
    trip_id, bk, _ = booked_flight(db, now)
    p1 = preview(db, now, trip_id, bk)
    p2 = preview(db, now, trip_id, bk)
    approve(db, now, trip_id, p1["preview_id"])
    with pytest.raises(DomainError, match="out of date"):
        approve(db, now, trip_id, p2["preview_id"])


def test_missing_wrong_and_foreign_previews(db, now):
    trip_id, bk, _ = booked_flight(db, now)
    with pytest.raises(DomainError) as e:
        approve(db, now, trip_id, None)
    assert "Run preview_change first" in e.value.message
    p = preview(db, now, trip_id, bk)
    with pytest.raises(DomainError, match="is for a cancel, not a change"):
        approve(db, now, trip_id, p["preview_id"], action="change")
    other = new_trip(db, now)
    with pytest.raises(DomainError, match="can't find preview"):
        approve(db, now, other, p["preview_id"])


def test_expired_preview(db, now):
    trip_id, bk, _ = booked_flight(db, now)
    p = preview(db, now, trip_id, bk)
    with pytest.raises(DomainError, match="expired"):
        approve(db, now + timedelta(minutes=16), trip_id, p["preview_id"])


def test_cancelled_booking_cannot_be_previewed_again(db, now):
    trip_id, bk, _ = booked_flight(db, now)
    p = preview(db, now, trip_id, bk)
    approve(db, now, trip_id, p["preview_id"])
    with pytest.raises(DomainError, match="already cancelled"):
        preview(db, now, trip_id, bk)


def test_preview_lists_dependents(db, now):
    trip_id, bk, _ = booked_flight(db, now)
    stay = search.search_stays(db, city="GOI", check_in="2027-01-15", check_out="2027-01-17",
                               guests=2, max_price_per_night_rupees=None, min_rating=None,
                               sort_by="price", limit=1, now=now)["results"][0]
    book(db, now, trip_id, stay["quote_id"])
    out = preview(db, now, trip_id, bk)
    assert "1 item(s) depend on this booking" in out["dependents_warning"]
    rid, _ = approve(db, now, trip_id, out["preview_id"])
    assert "still booked" in changes.reply(db, rid, False)["dependents_warning"]


# --- change ---------------------------------------------------------------------


def test_change_flight_moves_money_and_seats(db, now):
    trip_id, bk, opts = booked_flight(db, now)
    item_id = db.scalar(select(TripItem.id).where(TripItem.booking_id == bk))
    old_inv, units = next(iter(lines(db, bk).items()))
    old_held = cap(db, old_inv)
    new_quote = opts[1]
    p = preview(db, now, trip_id, bk, "change", new_quote["quote_id"])
    assert p["new_charge"] == new_quote["quoted_price"] and p["refund"] == opts[0]["quoted_price"]
    rid, _ = approve(db, now, trip_id, p["preview_id"], "change")

    r = db.get(Receipt, rid)
    new_bk = r.booking_id
    new_inv = next(iter(lines(db, new_bk)))
    assert db.get(Booking, bk).status == "replaced"
    assert db.get(Booking, new_bk).status == "confirmed"
    assert db.scalar(select(TripItem.booking_id).where(TripItem.id == item_id)) == new_bk
    assert cap(db, old_inv) == old_held + units
    kinds = sorted((e.entry_type, e.amount_paise) for e in db.scalars(
        select(LedgerEntry).where(LedgerEntry.receipt_id == rid)))
    assert kinds == sorted([("charge", new_quote["quoted_price_inr"] * 100),
                            ("refund", opts[0]["quoted_price_inr"] * 100)])
    assert totals(db, trip_id).net_paise == new_quote["quoted_price_inr"] * 100
    assert rc.verify(db, rid)["valid"] is True
    out = changes.reply(db, rid, False)
    assert out["message"].startswith("Changed") and new_inv
    assert out["trip_total"] == new_quote["quoted_price"]


def test_change_to_sold_out_option_keeps_old_booking(db, now):
    trip_id, bk, opts = booked_flight(db, now)
    p = preview(db, now, trip_id, bk, "change", opts[1]["quote_id"])
    target = db.scalar(select(Inventory.id).where(Inventory.title == opts[1]["flight"],
                                                  Inventory.id.like("%-20270115")))
    old_inv = next(iter(lines(db, bk)))
    old_held = cap(db, old_inv)
    db.execute(update(Inventory).where(Inventory.id == target).values(capacity_left=1))
    with pytest.raises(DomainError) as e:
        approve(db, now, trip_id, p["preview_id"], "change")
    assert e.value.message.startswith("Sold out") and f"Booking {bk} is unchanged" in e.value.message
    assert db.get(Booking, bk).status == "confirmed"
    assert cap(db, old_inv) == old_held
    assert db.get(Preview, p["preview_id"]).consumed_at is None


def test_extending_a_stay_reuses_nights_already_held(db, now):
    """Shared nights net to zero, so a full hotel can still be extended (D24)."""
    trip_id = new_trip(db, now)
    three = search.search_stays(db, city="GOI", check_in="2027-02-01", check_out="2027-02-04",
                                guests=2, max_price_per_night_rupees=None, min_rating=None,
                                sort_by="price", limit=1, now=now)["results"][0]
    bk = book(db, now, trip_id, three["quote_id"])
    held = list(lines(db, bk))
    # Everyone else fills the hotel on the nights we already hold.
    db.execute(update(Inventory).where(Inventory.id.in_(held)).values(capacity_left=0))
    # A search would now hide this hotel, so build the 4-night quote directly: this test
    # checks the capacity maths of a change, not the search.
    from receipts.domain import quotes
    from receipts.domain.inventory import Line, Offer
    fourth = db.scalar(select(Inventory).where(
        Inventory.product_code == db.scalar(select(Inventory.product_code)
                                            .where(Inventory.id == held[0])),
        Inventory.id.like("%-20270204")))
    offer = Offer(kind="stay", product_code=fourth.product_code, title=fourth.title,
                  city_code="GOI", starts_at=fourth.starts_at, ends_at=fourth.ends_at, units=1,
                  lines=[Line(i, db.get(Inventory, i).price_paise) for i in held + [fourth.id]],
                  capacity_left=0)
    q = quotes.issue(db, [offer], {"search": "test"}, now)[0]
    p = preview(db, now, trip_id, bk, "change", q.id)
    rid, _ = approve(db, now, trip_id, p["preview_id"], "change")
    assert [cap(db, i) for i in held] == [0, 0, 0]
    assert len(lines(db, db.get(Receipt, rid).booking_id)) == 4
    assert rc.verify(db, rid)["valid"] is True
