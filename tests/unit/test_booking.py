"""S3: trips, book_item, idempotency, ledger, receipts and tamper detection (D20-D22)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import func, select, text, update

from twostep import confirm_and_book
from receipts.domain import booking, search, trips
from receipts.domain import receipts as rc
from receipts.domain.ledger import totals
from receipts.errors import DomainError
from receipts.models import Booking, Inventory, LedgerEntry, QuoteLine, Receipt, Trip, TripItem


def new_trip(db, now, budget=50000, travellers=2):
    rid = trips.create(db, budget_rupees=budget, travellers=travellers, home_city="Mumbai",
                       label="Test trip", preferences=None, now=now)
    return db.get(Receipt, rid).trip_id


def flight_quote(db, now, passengers=2, date="2027-01-15", origin="BOM", dest="GOI"):
    out = search.search_flights(db, origin=origin, destination=dest, date=date,
                                passengers=passengers, max_price_rupees=None, sort_by="price",
                                limit=4, now=now)
    return out["results"][0]


def stay_quote(db, now):
    out = search.search_stays(db, city="GOI", check_in="2027-01-15", check_out="2027-01-18",
                              guests=2, max_price_per_night_rupees=None, min_rating=None,
                              sort_by="price", limit=1, now=now)
    return out["results"][0]


def inv_of(db, quote_id):
    return db.scalars(select(QuoteLine.inventory_id).where(QuoteLine.quote_id == quote_id)
                      .order_by(QuoteLine.inventory_id)).all()


def capacity(db, inv_id):
    return db.scalar(select(Inventory.capacity_left).where(Inventory.id == inv_id))


# --- create_trip -------------------------------------------------------------


def test_create_trip_starts_chain_at_genesis(db, now):
    trip_id = new_trip(db, now)
    assert trip_id.startswith("trp_") and len(trip_id) == 26
    r = db.scalar(select(Receipt).where(Receipt.trip_id == trip_id))
    assert r.seq == 1 and r.action == "create_trip"
    assert r.prev_hash == rc.genesis_hash(trip_id)
    assert r.payload["trip"]["budget_paise"] == 5_000_000
    assert rc.verify(db, r.id)["valid"] is True


@pytest.mark.parametrize("kw,needle", [
    (dict(budget_rupees=0), "budget"),
    (dict(budget_rupees=-10), "budget"),
    (dict(budget_rupees="lots"), "budget"),
    (dict(travellers=0), "travellers"),
    (dict(home_city="Atlantis"), "Atlantis"),
    (dict(preferences="x" * 600), "under 500"),
])
def test_create_trip_errors(db, now, kw, needle):
    args = dict(budget_rupees=50000, travellers=2, home_city=None, label=None,
                preferences=None, now=now)
    args.update(kw)
    with pytest.raises(DomainError) as e:
        trips.create(db, **args)
    assert needle in e.value.message and len(e.value.alternatives) == 2


# --- book_item -------------------------------------------------------------------


def test_book_flight_writes_everything_and_chains(db, now):
    trip_id = new_trip(db, now)
    q = flight_quote(db, now)
    inv = inv_of(db, q["quote_id"])[0]
    before = capacity(db, inv)

    rid, dup = confirm_and_book(db, trip_id=trip_id, quote_id=q["quote_id"], now=now)

    assert dup is False
    assert capacity(db, inv) == before - 2
    r = db.get(Receipt, rid)
    first = db.scalar(select(Receipt).where(Receipt.trip_id == trip_id, Receipt.seq == 1))
    assert r.seq == 2 and r.prev_hash == first.hash
    b = db.get(Booking, r.booking_id)
    assert b.total_paise == q["quoted_price_inr"] * 100
    assert r.payload["booking"]["total_paise"] == b.total_paise
    assert r.payload["ledger"][0]["amount_paise"] == b.total_paise
    assert db.get(Trip, trip_id).version == 2
    assert totals(db, trip_id).charged_paise == b.total_paise
    assert db.scalar(select(func.count()).select_from(TripItem)
                     .where(TripItem.trip_id == trip_id)) == 1


def test_reply_is_built_from_database_and_ends_with_totals(db, now):
    trip_id = new_trip(db, now)
    q = flight_quote(db, now)
    rid, dup = confirm_and_book(db, trip_id=trip_id, quote_id=q["quote_id"], now=now)
    out = booking.reply(db, rid, dup)
    assert out["ok"] and out["duplicate"] is False
    assert out["receipt"]["receipt_id"] == rid and "hash verified" in out["receipt"]["read_back"]
    assert out["booking"]["price"] == q["quoted_price"]
    assert list(out)[-3:] == ["changed", "trip_total", "remaining_budget"]
    assert out["trip_total"] == q["quoted_price"]
    assert "budget_warning" not in out


def activity_quote(db, now):
    out = search.search_activities(db, city="JAI", date="2027-01-15", participants=2,
                                   category=None, max_price_rupees=None, sort_by="time",
                                   limit=1, now=now)
    return out["results"][0]


@pytest.mark.parametrize("make,needle", [
    (lambda db, now: flight_quote(db, now), "passenger(s)"),
    (lambda db, now: stay_quote(db, now), "3 night(s), 1 room(s)"),
    (lambda db, now: activity_quote(db, now), "participant(s)"),
])
def test_reply_works_for_every_kind(db, now, make, needle):
    """Regression: stay and activity replies once failed on a missing origin city."""
    trip_id = new_trip(db, now)
    q = make(db, now)
    rid, dup = confirm_and_book(db, trip_id=trip_id, quote_id=q["quote_id"], now=now)
    out = booking.reply(db, rid, dup)
    assert out["ok"] is True, out
    assert needle in out["booking"]["what"]
    assert out["booking"]["price"] == q["quoted_price"]


def test_booking_price_is_the_quoted_price(db, now):
    trip_id = new_trip(db, now)
    q = flight_quote(db, now)
    inv = inv_of(db, q["quote_id"])[0]
    db.execute(update(Inventory).where(Inventory.id == inv)
               .values(price_paise=Inventory.price_paise + 99900))
    rid, _ = confirm_and_book(db, trip_id=trip_id, quote_id=q["quote_id"], now=now)
    assert db.get(Receipt, rid).payload["booking"]["total_paise"] == q["quoted_price_inr"] * 100


def test_same_quote_twice_returns_original_receipt(db, now):
    trip_id = new_trip(db, now)
    q = flight_quote(db, now)
    inv = inv_of(db, q["quote_id"])[0]
    before = capacity(db, inv)
    rid1, dup1 = confirm_and_book(db, trip_id=trip_id, quote_id=q["quote_id"], now=now)
    rid2, dup2 = confirm_and_book(db, trip_id=trip_id, quote_id=q["quote_id"], now=now)
    assert (dup1, dup2) == (False, True) and rid1 == rid2
    assert capacity(db, inv) == before - 2
    assert db.scalar(select(func.count()).select_from(LedgerEntry)
                     .where(LedgerEntry.trip_id == trip_id)) == 1
    out = booking.reply(db, rid2, dup2)
    assert out["duplicate"] and "Nothing new was charged" in out["message"]


def test_retry_after_quote_expired_still_returns_original(db, now):
    """A retry after a timeout must not say 'expired' if the first call succeeded."""
    trip_id = new_trip(db, now)
    q = flight_quote(db, now)
    rid1, _ = confirm_and_book(db, trip_id=trip_id, quote_id=q["quote_id"], now=now)
    rid2, dup = confirm_and_book(db, trip_id=trip_id, quote_id=q["quote_id"],
                             now=now + timedelta(hours=2))
    assert dup and rid2 == rid1


def test_expired_quote(db, now):
    trip_id = new_trip(db, now)
    q = flight_quote(db, now)
    with pytest.raises(DomainError, match="expired"):
        confirm_and_book(db, trip_id=trip_id, quote_id=q["quote_id"], now=now + timedelta(minutes=16))


def test_unknown_trip_and_quote(db, now):
    q = flight_quote(db, now)
    with pytest.raises(DomainError, match="can't find trip"):
        confirm_and_book(db, trip_id="trp_nope", quote_id=q["quote_id"], now=now)
    trip_id = new_trip(db, now)
    with pytest.raises(DomainError, match="don't recognise"):
        confirm_and_book(db, trip_id=trip_id, quote_id="q_nope", now=now)


def test_already_booked_with_another_quote(db, now):
    trip_id = new_trip(db, now)
    q1 = flight_quote(db, now)
    confirm_and_book(db, trip_id=trip_id, quote_id=q1["quote_id"], now=now)
    q2 = next(r for r in search.search_flights(
        db, origin="BOM", destination="GOI", date="2027-01-15", passengers=2,
        max_price_rupees=None, sort_by="price", limit=4, now=now)["results"]
        if r["flight"] == q1["flight"])
    with pytest.raises(DomainError) as e:
        confirm_and_book(db, trip_id=trip_id, quote_id=q2["quote_id"], now=now)
    assert "already has" in e.value.message and "Nothing new was booked" in e.value.message


def test_over_budget_warns_but_books(db, now):
    trip_id = new_trip(db, now, budget=1000)
    q = flight_quote(db, now)
    rid, _ = confirm_and_book(db, trip_id=trip_id, quote_id=q["quote_id"], now=now)
    assert db.get(Receipt, rid).payload["totals"]["over_budget"] is True
    out = booking.reply(db, rid, False)
    assert out["ok"] and "over its ₹1,000 budget" in out["budget_warning"]
    assert out["remaining_budget"].startswith("-₹")


def test_sold_out_changes_nothing(db, now):
    trip_id = new_trip(db, now)
    q = flight_quote(db, now)
    inv = inv_of(db, q["quote_id"])[0]
    db.execute(update(Inventory).where(Inventory.id == inv).values(capacity_left=1))
    with pytest.raises(DomainError) as e:
        confirm_and_book(db, trip_id=trip_id, quote_id=q["quote_id"], now=now)
    assert e.value.message.startswith("Sold out") and "Nothing was charged" in e.value.message
    assert "search_flights" in e.value.alternatives[0]
    assert capacity(db, inv) == 1
    assert db.get(Trip, trip_id).version == 1
    assert db.scalar(select(func.count()).select_from(Booking)
                     .where(Booking.trip_id == trip_id)) == 0


def test_stay_sold_out_on_last_night_rolls_back_earlier_nights(db, now):
    trip_id = new_trip(db, now)
    q = stay_quote(db, now)
    nights = inv_of(db, q["quote_id"])
    assert len(nights) == 3
    before = [capacity(db, n) for n in nights]
    db.execute(update(Inventory).where(Inventory.id == nights[-1]).values(capacity_left=0))
    with pytest.raises(DomainError, match="Sold out"):
        confirm_and_book(db, trip_id=trip_id, quote_id=q["quote_id"], now=now)
    assert [capacity(db, n) for n in nights[:2]] == before[:2]


def test_stay_booking_takes_every_night(db, now):
    trip_id = new_trip(db, now)
    q = stay_quote(db, now)
    nights = inv_of(db, q["quote_id"])
    before = [capacity(db, n) for n in nights]
    rid, _ = confirm_and_book(db, trip_id=trip_id, quote_id=q["quote_id"], now=now)
    assert [capacity(db, n) for n in nights] == [b - 1 for b in before]
    assert len(db.get(Receipt, rid).payload["booking"]["lines"]) == 3


# --- summary, ledger -----------------------------------------------------------------


def test_summary_and_ledger_add_up(db, now):
    trip_id = new_trip(db, now, budget=80000)
    f = flight_quote(db, now)
    s = stay_quote(db, now)
    confirm_and_book(db, trip_id=trip_id, quote_id=f["quote_id"], now=now)
    confirm_and_book(db, trip_id=trip_id, quote_id=s["quote_id"], now=now)
    summ = trips.summary(db, trip_id)
    assert summ["item_count"] == 2 and summ["receipts"] == 3
    assert summ["receipt_chain"] == "intact"
    spent = f["quoted_price_inr"] + s["quoted_price_inr"]
    from receipts.domain.formatting import inr

    assert summ["trip_total"] == inr(spent * 100)
    assert summ["remaining_budget"] == inr((80000 - spent) * 100)
    led = trips.ledger(db, trip_id)
    assert [r["seq"] for r in led["receipts"]] == [1, 2, 3]
    assert sum(e["amount_inr"] for e in led["entries"]) == spent
    assert totals(db, trip_id).remaining_paise == (80000 - spent) * 100


def test_unknown_trip_summary(db):
    with pytest.raises(DomainError, match="can't find trip"):
        trips.summary(db, "trp_missing")


# --- verify_receipt and tampering ------------------------------------------------------


def _booked(db, now):
    trip_id = new_trip(db, now)
    q = flight_quote(db, now)
    rid, _ = confirm_and_book(db, trip_id=trip_id, quote_id=q["quote_id"], now=now)
    return trip_id, rid


def test_genuine_receipt_verifies(db, now):
    _, rid = _booked(db, now)
    out = rc.verify(db, rid)
    assert out["valid"] is True and all(c["passed"] for c in out["checks"])
    assert {c["check"] for c in out["checks"]} == {"hash", "chain", "ledger", "booking"}


def test_tampered_receipt_payload_is_caught(db, now):
    """Even a database superuser who bypasses the append-only trigger is caught."""
    trip_id, rid = _booked(db, now)
    db.execute(text("ALTER TABLE receipts DISABLE TRIGGER receipts_no_update"))
    db.execute(text(
        "UPDATE receipts SET payload = jsonb_set(payload, '{booking,total_paise}', '100') "
        "WHERE id = :id"), {"id": rid})
    db.execute(text("ALTER TABLE receipts ENABLE TRIGGER receipts_no_update"))
    db.expire_all()
    out = rc.verify(db, rid)
    assert out["valid"] is False
    failed = {c["check"] for c in out["checks"] if not c["passed"]}
    assert {"hash", "chain", "booking"} <= failed
    assert "does NOT check out" in out["summary"]
    assert trips.summary(db, trip_id)["receipt_chain"].startswith("BROKEN")


def test_tampered_ledger_amount_is_caught(db, now):
    _, rid = _booked(db, now)
    db.execute(update(LedgerEntry).where(LedgerEntry.receipt_id == rid).values(amount_paise=100))
    out = rc.verify(db, rid)
    assert out["valid"] is False
    assert [c["check"] for c in out["checks"] if not c["passed"]] == ["ledger"]


def test_broken_link_is_caught(db, now):
    trip_id, rid = _booked(db, now)
    db.execute(text("ALTER TABLE receipts DISABLE TRIGGER receipts_no_update"))
    db.execute(text("UPDATE receipts SET prev_hash = repeat('0', 64) WHERE id = :id"), {"id": rid})
    db.execute(text("ALTER TABLE receipts ENABLE TRIGGER receipts_no_update"))
    db.expire_all()
    out = rc.verify(db, rid)
    assert not out["valid"]
    chain = next(c for c in out["checks"] if c["check"] == "chain")
    assert "does not link" in chain["detail"]


def test_verify_unknown_receipt(db):
    with pytest.raises(DomainError, match="can't find receipt"):
        rc.verify(db, "rc_nothing")


def test_payload_rejects_floats():
    with pytest.raises(TypeError):
        rc._check_json_safe({"price": 1.5})


def test_reply_tells_assistant_to_quote_receipt_and_offer_verify(db, now):
    """D23: found in the first live Claude test, which never mentioned the receipt."""
    trip_id = new_trip(db, now)
    q = flight_quote(db, now)
    rid, _ = confirm_and_book(db, trip_id=trip_id, quote_id=q["quote_id"], now=now)
    out = booking.reply(db, rid, False)
    assert out["receipt_line"] == (
        f"Receipt {rid} (receipt #2 in this trip's chain), re-read from the database after "
        "it was saved.")
    assert f"receipt_id {rid}" in out["next_step"]
    assert "receipt #2" in out["next_step"]
    assert "verify_receipt" in out["next_step"]
    assert list(out)[-3:] == ["changed", "trip_total", "remaining_budget"]
