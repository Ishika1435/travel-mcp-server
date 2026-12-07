"""S5: break_my_trip, find_repairs and repair through preview/approve (D31-D39)."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy import func, select, text, update

from twostep import confirm_and_book
from receipts.config import IST
from receipts.domain import booking, changes, disruptions, reset, search, trips
from receipts.domain import receipts as rc
from receipts.domain.formatting import inr
from receipts.domain.ledger import totals
from receipts.domain.receipt_text import receipt_text
from receipts.errors import DomainError
from receipts.models import (
    Booking, BookingLine, Disruption, Inventory, LedgerEntry, Preview, Quote, QuoteLine,
    Receipt, Trip, TripItem,
)

DAY = "2027-01-15"


# --- helpers ------------------------------------------------------------------------


def new_trip(db, now, budget=300000):
    rid = trips.create(db, budget_rupees=budget, travellers=2, home_city=None, label="S5 test",
                       preferences=None, now=now)
    return db.get(Receipt, rid).trip_id


def flights(db, now, date=DAY, limit=20):
    return search.search_flights(db, origin="BOM", destination="GOI", date=date, passengers=2,
                                 max_price_rupees=None, sort_by="departure", limit=limit,
                                 now=now)["results"]


def same_day(o, label="15 Jan 2027"):
    """Departs and lands on that day."""
    return o["when"].count(label) == 2


def arrives(r):
    return datetime.strptime(r["arrives"], "%d %b %Y, %H:%M IST").replace(tzinfo=IST)


def daytime_flight(db, now):
    """A flight landing by 19:00, so short delays keep it on the same day."""
    return next(r for r in flights(db, now) if arrives(r).hour < 19)


def book(db, now, trip_id, quote_id):
    rid, _ = confirm_and_book(db, trip_id=trip_id, quote_id=quote_id, now=now)
    return db.get(Receipt, rid).booking_id


def item_of(db, booking_id):
    return db.scalar(select(TripItem).where(TripItem.booking_id == booking_id)
                     .execution_options(populate_existing=True))


def story(db, now, budget=300000):
    """Flight BOM->GOI on 15 Jan, stay 15-18 Jan, an activity on 16 Jan."""
    trip_id = new_trip(db, now, budget)
    f = book(db, now, trip_id, daytime_flight(db, now)["quote_id"])
    stay = search.search_stays(db, city="GOI", check_in=DAY, check_out="2027-01-18", guests=2,
                               max_price_per_night_rupees=None, min_rating=None,
                               sort_by="price", limit=1, now=now)["results"][0]
    s = book(db, now, trip_id, stay["quote_id"])
    act = search.search_activities(db, city="GOI", date="2027-01-16", participants=2,
                                   category=None, max_price_rupees=None, sort_by="time",
                                   limit=1, now=now)["results"][0]
    a = book(db, now, trip_id, act["quote_id"])
    return trip_id, f, s, a


def brk(db, now, trip_id, booking_id, kind="flight_cancelled", delay_hours=None):
    return disruptions.break_trip(db, trip_id=trip_id, booking_id=booking_id, kind=kind,
                                  delay_hours=delay_hours, now=now)


def all_receipts_valid(db, trip_id):
    ids = db.scalars(select(Receipt.id).where(Receipt.trip_id == trip_id)
                     .order_by(Receipt.seq)).all()
    bad = [(i, rc.verify(db, i)["summary"]) for i in ids if not rc.verify(db, i)["valid"]]
    assert not bad, bad
    return len(ids)


def preview(db, now, trip_id, booking_id, action="cancel", new_quote_id=None):
    return changes.preview(db, trip_id=trip_id, booking_id=booking_id, action=action,
                           new_quote_id=new_quote_id, now=now)


def approve(db, now, trip_id, preview_id, action="cancel"):
    return changes.approve(db, trip_id=trip_id, preview_id=preview_id, action=action, now=now)


def counts(db, trip_id):
    return (db.get(Trip, trip_id).version,
            db.scalar(select(func.count()).select_from(Receipt).where(Receipt.trip_id == trip_id)),
            db.scalar(select(func.count()).select_from(LedgerEntry)
                      .where(LedgerEntry.trip_id == trip_id)))


# --- breaking -----------------------------------------------------------------------


def test_flight_cancelled_marks_booking_and_records_a_receipt(db, now):
    trip_id, f, s, a = story(db, now)
    inv = db.scalar(select(BookingLine.inventory_id).where(BookingLine.booking_id == f))
    cap = db.scalar(select(Inventory.capacity_left).where(Inventory.id == inv))
    version = db.get(Trip, trip_id).version
    before = totals(db, trip_id)

    rid, dup = brk(db, now, trip_id, f)

    assert dup is False
    assert db.get(Booking, f).status == "disrupted" and item_of(db, f).status == "disrupted"
    assert db.get(Trip, trip_id).version == version + 1
    assert db.scalar(select(Inventory.capacity_left).where(Inventory.id == inv)) == cap
    assert totals(db, trip_id) == before  # no money moves
    r = db.get(Receipt, rid)
    assert r.action == "disruption" and r.seq == 5 and r.payload["ledger"] == []
    d = r.payload["disruption"]
    assert d["kind"] == "flight_cancelled" and d["simulated"] is True
    assert {x["item_id"] for x in r.payload["at_risk"]} == {item_of(db, s).id, item_of(db, a).id}
    assert db.get(Disruption, d["id"]).repaired_at is None
    assert rc.verify(db, rid)["valid"] is True

    out = disruptions.break_reply(db, rid, dup)
    assert out["ok"] and "2 other item(s) are now at risk" in out["message"]
    assert "demo tool" in out["demo_only"] and "sample-data refunds for the demo" in out["demo_only"]
    assert out["page"].endswith(f"/receipt/{rid}")
    assert "in full, including the last lines" in out["next_step"]
    assert "find_repairs" in out["next_step"]
    assert list(out)[-3:] == ["changed", "trip_total", "remaining_budget"]
    t = out["receipt_text"]
    assert "Action: Disruption (simulated by break_my_trip, demo only)" in t
    assert "flight cancelled by the airline (simulated)" in t and "At risk:" in t
    assert "No money moved." in t and t.splitlines()[-1] == f'Check it: verify_receipt("{rid}")'


@pytest.mark.parametrize("which,kind", [("s", "stay_unavailable"), ("a", "activity_closed")])
def test_stay_and_activity_kinds(db, now, which, kind):
    trip_id, f, s, a = story(db, now)
    bk = {"s": s, "a": a}[which]
    rid, _ = brk(db, now, trip_id, bk, kind)
    assert db.get(Booking, bk).status == "disrupted"
    assert rc.verify(db, rid)["valid"] is True
    out = disruptions.find_repairs(db, trip_id, now)
    assert out["repairs"][0]["booking_id"] == bk and out["repairs"][0]["status"] == "needs repair"
    if kind == "stay_unavailable":  # the activity it covered is now at risk too
        assert [x["kind"] for x in out["repairs"]] == ["stay", "activity"]
        own = db.scalar(select(Inventory.product_code).join(
            BookingLine, BookingLine.inventory_id == Inventory.id).where(
            BookingLine.booking_id == bk).limit(1))
        for o in out["repairs"][0]["options"]:  # never the hotel that can't honour it
            q = db.get(Quote, o["quote_id"])
            assert q.product_code != own


# --- delay: an overlay that changes nothing receipts hash ------------------------------


def test_short_delay_changes_nothing_earlier_receipts_hash(db, now):
    trip_id, f, s, a = story(db, now)
    item = item_of(db, f)
    times = (item.starts_at, item.ends_at)
    snap = rc.booking_snapshot(db, f)
    inv = db.scalar(select(Inventory).join(BookingLine, BookingLine.inventory_id == Inventory.id)
                    .where(BookingLine.booking_id == f))
    inv_times = (inv.starts_at, inv.ends_at, inv.capacity_left)

    rid, _ = brk(db, now, trip_id, f, "flight_delayed", 2)

    assert db.get(Booking, f).status == "confirmed"
    item = item_of(db, f)
    assert (item.starts_at, item.ends_at) == times and item.status == "booked"
    db.refresh(inv)
    assert (inv.starts_at, inv.ends_at, inv.capacity_left) == inv_times
    assert rc.booking_snapshot(db, f) == snap
    d = db.get(Disruption, db.get(Receipt, rid).payload["disruption"]["id"])
    assert datetime.fromisoformat(d.details["new"]["ends_at"]) == times[1] + timedelta(hours=2)
    assert all_receipts_valid(db, trip_id) == 5
    assert db.get(Receipt, rid).payload["at_risk"] == []
    assert "Delayed by 2 hours" in receipt_text(db, rid)

    summary = trips.summary(db, trip_id)
    flight = next(i for i in summary["items"] if i["booking_id"] == f)
    assert flight["delay"].startswith("Delayed by 2 hours")
    assert summary["open_disruptions"][0]["status"] == "no action needed"

    before = counts(db, trip_id)
    out = disruptions.find_repairs(db, trip_id, now)
    assert out["repairs"] == [] and "need no action" in out["message"]
    assert counts(db, trip_id) == before  # find_repairs writes no closure or acceptance
    db.expire_all()
    assert db.get(Disruption, d.id).repaired_at is None  # stays open, blocks nothing
    # Blocks nothing: the trip can still book.
    more = search.search_activities(db, city="GOI", date="2027-01-17", participants=2,
                                    category=None, max_price_rupees=None, sort_by="time",
                                    limit=1, now=now)["results"][0]
    book(db, now, trip_id, more["quote_id"])


def test_long_delay_puts_stay_and_activity_at_risk_in_order(db, now):
    trip_id, f, s, a = story(db, now)
    rid, _ = brk(db, now, trip_id, f, "flight_delayed", 24)
    at_risk = db.get(Receipt, rid).payload["at_risk"]
    assert [x["item_id"] for x in at_risk] == [item_of(db, s).id, item_of(db, a).id]
    assert "after the check-in day" in at_risk[0]["reason"]
    out = disruptions.find_repairs(db, trip_id, now)
    assert [x["kind"] for x in out["repairs"]] == ["flight", "stay", "activity"]
    assert out["repairs"][0]["status"] == "optional"
    assert out["repairs"][1]["status"] == "needs repair"
    for o in out["repairs"][1]["options"]:  # check-in moved to the new arrival day
        assert o["when"].startswith("16 Jan 2027")
    all_receipts_valid(db, trip_id)


def test_cancelled_flight_repair_order(db, now):
    trip_id, f, s, a = story(db, now)
    brk(db, now, trip_id, f)
    out = disruptions.find_repairs(db, trip_id, now)
    steps = out["repairs"]
    assert [x["kind"] for x in steps] == ["flight", "stay", "activity"]
    assert [x["step"] for x in steps] == [1, 2, 3]
    assert steps[0]["status"] == "needs repair" and steps[0]["repairable"] is True
    assert 1 <= len(steps[0]["options"]) <= 3
    assert steps[1]["status"] == "waiting" and steps[2]["status"] == "waiting"
    held = db.scalar(select(BookingLine.inventory_id).where(BookingLine.booking_id == f))
    for o in steps[0]["options"]:
        assert o["fits_budget"] is True
        assert o["refund_back"] == steps[0]["cancel_option"]["refund_back"]
        rows = set(db.scalars(select(QuoteLine.inventory_id)
                              .where(QuoteLine.quote_id == o["quote_id"])))
        assert rows and held not in rows  # a real quote, never the cancelled flight
    assert "preview_change" in steps[0]["next_call"] and f in steps[0]["next_call"]
    assert "Never suggest an option that isn't listed" in out["next_step"]
    assert list(out)[-3:] == ["changed", "trip_total", "remaining_budget"]


# --- who pays (D33) -----------------------------------------------------------------


def test_full_refund_inside_48_hours_for_disrupted_and_at_risk_items(db, now):
    trip_id, f, s, a = story(db, now)
    late = item_of(db, f).starts_at - timedelta(hours=10)
    brk(db, late, trip_id, f)
    pf = preview(db, late, trip_id, f)
    assert pf["refund"] == inr(db.get(Booking, f).total_paise)
    assert pf["refund_basis"].startswith("provider disruption dr_")
    ps = preview(db, late, trip_id, s)
    assert ps["refund"] == inr(db.get(Booking, s).total_paise)
    assert ps["refund_basis"].startswith("knock-on from provider disruption dr_")
    rid, _ = approve(db, late, trip_id, ps["preview_id"])
    r = db.get(Receipt, rid)
    assert r.payload["refund_basis"]["type"] == "knock_on"
    assert "Refund basis: knock-on from provider disruption dr_" in receipt_text(db, rid)
    assert rc.verify(db, rid)["valid"] is True


def test_knock_on_no_longer_at_risk_follows_d25(db, now):
    trip_id, f, s, a = story(db, now)
    brk(db, now, trip_id, f)
    step = disruptions.find_repairs(db, trip_id, now)["repairs"][0]
    opt = next(o for o in step["options"] if same_day(o))
    p = preview(db, now, trip_id, f, "change", opt["quote_id"])
    approve(db, now, trip_id, p["preview_id"], "change")
    late = item_of(db, s).starts_at - timedelta(hours=20)
    ps = preview(db, late, trip_id, s)
    assert "50%" in ps["refund_reason"] and ps["refund_basis"] == "standard 48-hour policy"


@pytest.mark.parametrize("hours,full", [(2, False), (3, True)])
def test_delay_refund_threshold(db, now, hours, full):
    trip_id, f, s, a = story(db, now)
    late = item_of(db, f).starts_at - timedelta(hours=10)
    brk(db, late, trip_id, f, "flight_delayed", hours)
    p = preview(db, late, trip_id, f)
    total = db.get(Booking, f).total_paise
    if full:
        assert p["refund"] == inr(total)
        assert p["refund_basis"].startswith("provider delay of 3 hours")
    else:
        assert p["refund"] == inr((total // 2) // 100 * 100)
        assert "under 3 hours, so the standard 48-hour policy applies" in p["refund_basis"]
    rid, _ = approve(db, late, trip_id, p["preview_id"])
    t = receipt_text(db, rid)
    assert "Refund basis: " + ("provider delay" if full else "delay of 2 hours") in t
    all_receipts_valid(db, trip_id)


# --- repair and closure (D34) -----------------------------------------------------------


def test_same_day_repair_closes_the_disruption(db, now):
    trip_id, f, s, a = story(db, now)
    rid_break, _ = brk(db, now, trip_id, f)
    did = db.get(Receipt, rid_break).payload["disruption"]["id"]
    step = disruptions.find_repairs(db, trip_id, now)["repairs"][0]
    opt = next(o for o in step["options"] if same_day(o))
    p = preview(db, now, trip_id, f, "change", opt["quote_id"])
    assert p["refund"] == inr(db.get(Booking, f).total_paise)
    rid, _ = approve(db, now, trip_id, p["preview_id"], "change")

    r = db.get(Receipt, rid)
    assert r.payload["disruptions_closed"] == [did]
    assert r.payload["refund_basis"]["type"] == "provider_disruption"
    assert db.get(Disruption, did).repaired_at is not None
    assert db.get(Booking, f).status == "replaced"
    assert item_of(db, r.booking_id).status == "repaired"
    out = changes.reply(db, rid, False)
    assert did in out["disruptions_closed"] and out["page"].endswith(rid)
    t = out["receipt_text"]
    assert "Refund basis: provider disruption" in t and f"closed by this repair: {did}" in t
    assert disruptions.find_repairs(db, trip_id, now)["open_disruptions"] == []
    all_receipts_valid(db, trip_id)


def test_next_day_repair_leaves_the_stay_at_risk(db, now):
    trip_id, f, s, a = story(db, now)
    brk(db, now, trip_id, f)
    nxt = next(r for r in flights(db, now, "2027-01-16") if arrives(r).hour < 12)
    p = preview(db, now, trip_id, f, "change", nxt["quote_id"])
    rid, _ = approve(db, now, trip_id, p["preview_id"], "change")
    assert "disruptions_closed" not in db.get(Receipt, rid).payload
    assert "still open" in changes.reply(db, rid, False)["disruptions_open"]
    out = disruptions.find_repairs(db, trip_id, now)
    stay = next(x for x in out["repairs"] if x["kind"] == "stay")
    assert stay["status"] == "needs repair" and "after the check-in day" in stay["why"]
    assert all(o["when"].startswith("16 Jan 2027") for o in stay["options"])
    ps = preview(db, now, trip_id, s)
    assert ps["refund_basis"].startswith("knock-on")
    all_receipts_valid(db, trip_id)


def test_cancelling_the_flight_closes_nothing_while_the_stay_is_stranded(db, now):
    trip_id, f, s, a = story(db, now)
    brk(db, now, trip_id, f)
    approve(db, now, trip_id, preview(db, now, trip_id, f)["preview_id"])
    out = disruptions.find_repairs(db, trip_id, now)
    stay = next(x for x in out["repairs"] if x["kind"] == "stay")
    assert stay["repairable"] is False and "Nothing on this trip gets to Goa" in stay["reasons"][0]
    assert stay["what_could_change"] and stay["cancel_option"]["call"].endswith("action='cancel')")
    # Cancelling the stay and the activity (approved repairs) closes it.
    approve(db, now, trip_id, preview(db, now, trip_id, s)["preview_id"])
    rid, _ = approve(db, now, trip_id, preview(db, now, trip_id, a)["preview_id"])
    assert db.get(Receipt, rid).payload.get("disruptions_closed")
    assert totals(db, trip_id).net_paise == 0  # everything refunded in full
    all_receipts_valid(db, trip_id)


def test_change_back_to_the_cancelled_flight_is_refused(db, now):
    trip_id, f, s, a = story(db, now)
    title = db.scalar(select(Inventory.title).join(
        BookingLine, BookingLine.inventory_id == Inventory.id).where(BookingLine.booking_id == f))
    brk(db, now, trip_id, f)
    same = next(r for r in flights(db, now) if r["flight"] == title)
    with pytest.raises(DomainError, match="the provider cancelled"):
        preview(db, now, trip_id, f, "change", same["quote_id"])


# --- honest failure (D36) -----------------------------------------------------------


def test_no_seats_anywhere_is_not_repairable(db, now):
    trip_id, f, s, a = story(db, now)
    lo = datetime(2027, 1, 13, tzinfo=IST)
    db.execute(update(Inventory).where(
        Inventory.kind == "flight", Inventory.origin_code == "BOM", Inventory.city_code == "GOI",
        Inventory.starts_at >= lo, Inventory.starts_at < lo + timedelta(days=5),
    ).values(capacity_left=0))
    brk(db, now, trip_id, f)
    out = disruptions.find_repairs(db, trip_id, now)
    step = out["repairs"][0]
    assert out["ok"] is True and step["repairable"] is False and step["options"] == []
    assert "No Mumbai to Goa flight from" in step["reasons"][0]
    assert step["what_could_change"] and "options_over_budget" not in step
    assert out["not_repairable"][0].startswith("Step 1")


def test_budget_too_small_lists_real_options_separately(db, now):
    trip_id, f, s, a = story(db, now)
    brk(db, now, trip_id, f)
    db.execute(update(Trip).where(Trip.id == trip_id).values(budget_paise=100))
    step = disruptions.find_repairs(db, trip_id, now)["repairs"][0]
    assert step["repairable"] is False and step["options"] == []
    assert step["options_over_budget"] and all(not o["fits_budget"]
                                               for o in step["options_over_budget"])
    assert "over budget" in step["reasons"][-1]
    assert step["what_could_change"][0].startswith("Raise the budget by")


# --- refusals -------------------------------------------------------------------------


def test_bad_input_is_refused_plainly(db, now):
    trip_id, f, s, a = story(db, now)
    other, of, _, _ = story(db, now)
    cases = [
        (dict(booking_id=of), "has no booking"),
        (dict(booking_id="bk_nope"), "has no booking"),
        (dict(kind="volcano"), "kind must be one of"),
        (dict(kind="stay_unavailable"), "applies to a stay booking"),
        (dict(kind="flight_delayed"), "delay hours"),
        (dict(kind="flight_delayed", delay_hours=30), "delay hours"),
        (dict(delay_hours=2), "only applies to kind='flight_delayed'"),
        (dict(trip_id="trp_unknown"), "can't find trip"),
    ]
    for kw, needle in cases:
        args = dict(trip_id=trip_id, booking_id=f, kind="flight_cancelled", delay_hours=None,
                    now=now) | kw
        with pytest.raises(DomainError) as e:
            disruptions.break_trip(db, **args)
        assert needle in e.value.message and len(e.value.alternatives) == 2, (kw, e.value.message)
    assert db.get(Booking, of).status == "confirmed"
    assert db.scalar(select(func.count()).select_from(Disruption)
                     .where(Disruption.trip_id.in_([trip_id, other]))) == 0


def test_breaking_twice(db, now):
    trip_id, f, s, a = story(db, now)
    rid1, _ = brk(db, now, trip_id, f)
    before = counts(db, trip_id)
    rid2, dup = brk(db, now, trip_id, f)
    assert dup is True and rid2 == rid1 and counts(db, trip_id) == before
    assert "already has that disruption" in disruptions.break_reply(db, rid2, dup)["message"]
    with pytest.raises(DomainError, match="already disrupted"):
        brk(db, now, trip_id, f, "flight_delayed", 2)
    d1, _ = brk(db, now, trip_id, s, "stay_unavailable")
    assert d1 != rid1


def test_the_same_delay_twice_returns_the_first(db, now):
    trip_id, f, s, a = story(db, now)
    rid1, _ = brk(db, now, trip_id, f, "flight_delayed", 2)
    rid2, dup = brk(db, now, trip_id, f, "flight_delayed", 2)
    assert dup and rid1 == rid2


def test_other_trip_holding_the_same_flight_is_untouched(db, now):
    trip_a, fa, _, _ = story(db, now)
    title = db.scalar(select(Inventory.title).join(
        BookingLine, BookingLine.inventory_id == Inventory.id).where(BookingLine.booking_id == fa))
    trip_b = new_trip(db, now)
    fb = book(db, now, trip_b, next(r for r in flights(db, now) if r["flight"] == title)["quote_id"])
    inv = db.scalar(select(BookingLine.inventory_id).where(BookingLine.booking_id == fb))
    cap = db.scalar(select(Inventory.capacity_left).where(Inventory.id == inv))
    receipts_b = counts(db, trip_b)

    brk(db, now, trip_a, fa)
    brk(db, now, trip_a, fa, "flight_cancelled")

    assert db.get(Booking, fb).status == "confirmed" and item_of(db, fb).status == "booked"
    assert db.scalar(select(Inventory.capacity_left).where(Inventory.id == inv)) == cap
    assert counts(db, trip_b) == receipts_b
    assert trips.summary(db, trip_b)["open_disruptions"] == []
    all_receipts_valid(db, trip_b)


# --- receipts ---------------------------------------------------------------------------


def test_disruption_receipt_fails_when_tampered(db, now):
    trip_id, f, s, a = story(db, now)
    rid, _ = brk(db, now, trip_id, f)
    db.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    db.execute(text("ALTER TABLE receipts DISABLE TRIGGER receipts_no_update"))
    db.execute(text("UPDATE receipts SET payload = jsonb_set(payload, '{at_risk}', '[]') "
                    "WHERE id = :id"), {"id": rid})
    db.execute(text("ALTER TABLE receipts ENABLE TRIGGER receipts_no_update"))
    db.expire_all()
    assert rc.verify(db, rid)["valid"] is False
    assert receipt_text(db, rid).startswith("WARNING: THIS RECEIPT DOES NOT CHECK OUT.")


def test_earlier_receipts_verify_after_delay_cancellation_and_repair(db, now):
    trip_id, f, s, a = story(db, now)
    brk(db, now, trip_id, f, "flight_delayed", 2)
    assert all_receipts_valid(db, trip_id) == 5
    brk(db, now, trip_id, f, "flight_cancelled")  # allowed on top of an open delay
    assert all_receipts_valid(db, trip_id) == 6
    step = disruptions.find_repairs(db, trip_id, now)["repairs"][0]
    assert step["refund_basis"].startswith("provider disruption")  # the cancel wins over the delay
    p = preview(db, now, trip_id, f, "change", step["options"][0]["quote_id"])
    approve(db, now, trip_id, p["preview_id"], "change")
    assert all_receipts_valid(db, trip_id) == 7


# --- previews and other writes ---------------------------------------------------------


def test_break_makes_an_open_preview_stale(db, now):
    trip_id, f, s, a = story(db, now)
    p = preview(db, now, trip_id, s)
    brk(db, now, trip_id, f)
    with pytest.raises(DomainError, match="out of date"):
        approve(db, now, trip_id, p["preview_id"])
    assert db.get(Booking, s).status == "confirmed"
    assert db.get(Preview, p["preview_id"]).consumed_at is None


def test_find_repairs_writes_only_quotes(db, now):
    trip_id, f, s, a = story(db, now)
    brk(db, now, trip_id, f)
    before = counts(db, trip_id)
    quotes_before = db.scalar(select(func.count()).select_from(Quote))
    out = disruptions.find_repairs(db, trip_id, now)
    out2 = disruptions.find_repairs(db, trip_id, now)
    assert counts(db, trip_id) == before
    assert db.scalar(select(func.count()).select_from(Quote)) > quotes_before
    assert out2["open_disruptions"] == out["open_disruptions"]
    assert db.scalar(select(func.count()).select_from(Disruption).where(
        Disruption.trip_id == trip_id, Disruption.repaired_at.is_not(None))) == 0
    assert "never closes" in out["changed"]


def test_nothing_disrupted(db, now):
    trip_id, *_ = story(db, now)
    out = disruptions.find_repairs(db, trip_id, now)
    assert out["ok"] and out["repairs"] == [] and "Nothing on this trip is disrupted" in out["message"]


def test_reset_gives_back_disrupted_seats(db, now):
    trip_id, f, s, a = story(db, now)
    inv = db.scalar(select(BookingLine.inventory_id).where(BookingLine.booking_id == f))
    cap = db.scalar(select(Inventory.capacity_left).where(Inventory.id == inv))
    brk(db, now, trip_id, f)
    reset.reset(db, trip_id, now)
    assert db.scalar(select(Inventory.capacity_left).where(Inventory.id == inv)) == cap + 2
    assert db.scalar(select(func.count()).select_from(Disruption)
                     .where(Disruption.trip_id == trip_id)) == 0


def test_summary_lists_open_disruptions(db, now):
    trip_id, f, s, a = story(db, now)
    brk(db, now, trip_id, f)
    out = trips.summary(db, trip_id)
    d = out["open_disruptions"][0]
    assert d["kind"] == "flight_cancelled" and d["status"] == "needs repair"
    assert len(d["at_risk"]) == 2 and "find_repairs" in out["repair_hint"]


# --- descriptions (D39) -----------------------------------------------------------------


async def test_descriptions():
    from mcp import Client

    from receipts.server import mcp

    async with Client(mcp) as client:
        tools = {t.name: t.description for t in (await client.list_tools()).tools}
    b = tools["break_my_trip"]
    assert b.startswith("DEMO TOOL: simulates a provider disruption on one booking of this trip "
                        "only. Real inventory and other trips are not affected.")
    assert "demo-only" in b and "sample-data refunds for the demo" in b
    assert "Use it only when the user asks to test or break their trip" in b
    assert "find_repairs" in b and "in full" not in b  # D50: brief by default
    r = tools["find_repairs"]
    for needle in ("quoted for 15 minutes", "order given", "Call find_repairs again",
                   "repairable is false", "Never suggest an option that isn't listed"):
        assert needle in r, needle
