"""D55-D57: whole-trip booking and cancellation, itinerary, indicative FX, transfers in plans,
coordinated repairs and resending a confirmation email.

The bundle rules under test:
- book_trip step 1 books nothing; step 2 books every item in one transaction or none.
- A retry of step 2 returns the original receipts and charges nothing.
- cancel_trip shows the exact refunds (as cancelled one after another) and cancels nothing
  unless every refund still matches.
- Every receipt of a bundle verifies and the ledger matches.
"""

from __future__ import annotations

import pytest
from mcp import Client
from sqlalchemy import func, select

from receipts import brief
from receipts.domain import bundle, disruptions, fx, itinerary_view, ledger, mailer, search, trips
from receipts.domain import receipts as rc
from receipts.errors import DomainError
from receipts.models import Booking, EmailOutbox, LedgerEntry, Preview, Receipt

DAY = "2027-02-10"


def _trip(db, now, budget=500000):
    rid = trips.create(db, budget_rupees=budget, travellers=2, home_city=None, label=None,
                       preferences=None, now=now)
    return db.get(Receipt, rid).trip_id


def _quotes(db, now):
    f = search.search_flights(db, origin="DEL", destination="GOI", date=DAY, passengers=2,
                              max_price_rupees=None, sort_by="price", limit=1, now=now)
    s = search.search_stays(db, city="Goa", check_in=DAY, check_out="2027-02-12", guests=2,
                            max_price_per_night_rupees=None, min_rating=None, sort_by="price",
                            limit=1, now=now)
    a = search.search_activities(db, city="Goa", date="2027-02-11", participants=2,
                                 category=None, max_price_rupees=None, sort_by="price", limit=1,
                                 now=now)
    return [f["results"][0]["quote_id"], s["results"][0]["quote_id"],
            a["results"][0]["quote_id"]]


def _receipts(db, trip_id):
    return int(db.scalar(select(func.count()).select_from(Receipt)
                         .where(Receipt.trip_id == trip_id)))


# --- book_trip ---------------------------------------------------------------------------


def test_book_trip_preview_books_nothing_and_shows_one_total(db, now):
    trip_id = _trip(db, now)
    qids = _quotes(db, now)
    p = bundle.preview_booking(db, trip_id=trip_id, quote_ids=qids, now=now)
    assert p["status"] == "awaiting_confirmation" and p["booked"] is False
    assert len(p["items"]) == 3 and len(p["confirmation_ids"]) == 3
    assert p["total"].startswith("₹") and "book_trip" in p["next_step"]
    assert db.scalar(select(func.count()).select_from(Booking)
                     .where(Booking.trip_id == trip_id)) == 0
    assert _receipts(db, trip_id) == 1  # only the trip's creation receipt
    s = brief.shape("book_trip", p, None)["summary"]
    assert "one yes books all" in s and "| 3 |" in s and "Free cancellation" in s
    db.rollback()


def test_book_trip_books_all_with_verified_receipts_and_retry_is_free(db, now):
    trip_id = _trip(db, now)
    qids = _quotes(db, now)
    p = bundle.preview_booking(db, trip_id=trip_id, quote_ids=qids, now=now)
    res = bundle.book_all(db, trip_id=trip_id, quote_ids=p["quote_ids"],
                          confirmation_ids=p["confirmation_ids"], now=now)
    assert [d for _, d in res] == [False, False, False]
    for rid, _ in res:
        assert rc.verify(db, rid)["valid"]
    charged = db.scalar(select(func.sum(LedgerEntry.amount_paise))
                        .where(LedgerEntry.trip_id == trip_id, LedgerEntry.entry_type == "charge"))
    assert ledger.totals(db, trip_id).net_paise == charged
    # Retry: same receipts, nothing new.
    again = bundle.book_all(db, trip_id=trip_id, quote_ids=p["quote_ids"],
                            confirmation_ids=p["confirmation_ids"], now=now)
    assert [r for r, _ in again] == [r for r, _ in res] and all(d for _, d in again)
    assert _receipts(db, trip_id) == 4
    db.rollback()


def test_book_trip_is_all_or_nothing(db, now):
    trip_id = _trip(db, now)
    qids = _quotes(db, now)
    p = bundle.preview_booking(db, trip_id=trip_id, quote_ids=qids, now=now)
    bad = list(p["confirmation_ids"])
    bad[2] = bad[0]  # the third confirmation belongs to another quote
    sp = db.begin_nested()
    with pytest.raises(DomainError, match="Item 3 of 3 could not be booked.*Nothing on the trip"):
        bundle.book_all(db, trip_id=trip_id, quote_ids=p["quote_ids"], confirmation_ids=bad,
                        now=now)
    sp.rollback()  # what the server's transaction does on any error
    assert db.scalar(select(func.count()).select_from(Booking)
                     .where(Booking.trip_id == trip_id)) == 0
    assert _receipts(db, trip_id) == 1
    db.rollback()


def test_book_trip_needs_one_confirmation_per_quote(db, now):
    trip_id = _trip(db, now)
    qids = _quotes(db, now)
    p = bundle.preview_booking(db, trip_id=trip_id, quote_ids=qids, now=now)
    with pytest.raises(DomainError, match="one confirmation_id per quote_id"):
        bundle.book_all(db, trip_id=trip_id, quote_ids=p["quote_ids"],
                        confirmation_ids=p["confirmation_ids"][:2], now=now)
    with pytest.raises(DomainError, match="listed twice"):
        bundle.preview_booking(db, trip_id=trip_id, quote_ids=[qids[0], qids[0]], now=now)
    db.rollback()


# --- cancel_trip -------------------------------------------------------------------------


def _booked_trip(db, now):
    trip_id = _trip(db, now)
    p = bundle.preview_booking(db, trip_id=trip_id, quote_ids=_quotes(db, now), now=now)
    bundle.book_all(db, trip_id=trip_id, quote_ids=p["quote_ids"],
                    confirmation_ids=p["confirmation_ids"], now=now)
    return trip_id


def test_cancel_trip_preview_is_exact_and_changes_nothing(db, now):
    trip_id = _booked_trip(db, now)
    before = ledger.totals(db, trip_id).net_paise
    p = bundle.preview_cancel(db, trip_id=trip_id, now=now)
    assert p["status"] == "preview" and p["cancelled"] is False and len(p["items"]) == 3
    assert ledger.totals(db, trip_id).net_paise == before  # the simulation left no trace
    assert db.scalar(select(func.count()).select_from(Booking).where(
        Booking.trip_id == trip_id, Booking.status == "confirmed")) == 3
    res = bundle.cancel_all(db, trip_id=trip_id, preview_ids=p["preview_ids"], now=now)
    refunded = sum(int(db.get(Receipt, r).payload["refund_paise"]) for r, _ in res)
    shown = sum(int(db.get(Preview, i).payload["bundle_refund_paise"]) for i in p["preview_ids"])
    assert refunded == shown
    for rid, _ in res:
        assert rc.verify(db, rid)["valid"]
    assert db.scalar(select(func.count()).select_from(Booking).where(
        Booking.trip_id == trip_id, Booking.status == "confirmed")) == 0
    # Retry: the same receipts, nothing cancelled twice.
    again = bundle.cancel_all(db, trip_id=trip_id, preview_ids=p["preview_ids"], now=now)
    assert [r for r, _ in again] == [r for r, _ in res] and all(d for _, d in again)
    db.rollback()


def test_cancel_trip_aborts_if_a_refund_changed(db, now):
    trip_id = _booked_trip(db, now)
    p = bundle.preview_cancel(db, trip_id=trip_id, now=now)
    row = db.get(Preview, p["preview_ids"][1])
    row.payload = {**row.payload, "bundle_refund_paise": 1}  # not what it would refund now
    db.flush()
    sp = db.begin_nested()
    with pytest.raises(DomainError, match="Nothing was cancelled"):
        bundle.cancel_all(db, trip_id=trip_id, preview_ids=p["preview_ids"], now=now)
    sp.rollback()
    assert db.scalar(select(func.count()).select_from(Booking).where(
        Booking.trip_id == trip_id, Booking.status == "confirmed")) == 3
    db.rollback()


def test_cancel_trip_preview_counts_the_regret_window_limit(db, now, monkeypatch):
    """Cancelling one booking can change the next one's refund. With a limit of 1
    regret-window refund per trip, only the first item gets it; the preview must say so."""
    import receipts.domain.regret as regret

    trip_id = _trip(db, now)
    # Two flights starting within 48 hours: policy refund 50%, regret window refund 100%.
    soon = search.search_flights(db, origin="DEL", destination="BOM", date="2026-12-01",
                                 passengers=1, max_price_rupees=None, sort_by="price", limit=2,
                                 now=now)["results"]
    p = bundle.preview_booking(db, trip_id=trip_id, quote_ids=[r["quote_id"] for r in soon],
                               now=now)
    bundle.book_all(db, trip_id=trip_id, quote_ids=p["quote_ids"],
                    confirmation_ids=p["confirmation_ids"], now=now)
    monkeypatch.setattr(regret, "REGRET_MAX_PER_TRIP", 1)
    independent = [int(db.get(Preview, changes_preview(db, trip_id, b, now)).payload[
        "refund_paise"]) for b in db.scalars(select(Booking.id).where(
            Booking.trip_id == trip_id).order_by(Booking.created_at, Booking.id))]
    c = bundle.preview_cancel(db, trip_id=trip_id, now=now)
    shown = [int(db.get(Preview, i).payload["bundle_refund_paise"]) for i in c["preview_ids"]]
    paid = [int(db.get(Booking, i["booking_id"]).total_paise) for i in c["items"]]
    assert shown[0] == paid[0] and shown[1] == paid[1] // 2  # only the first gets the window
    assert independent[1] == paid[1]  # previewed alone, each would have looked fully refunded
    res = bundle.cancel_all(db, trip_id=trip_id, preview_ids=c["preview_ids"], now=now)
    got = [int(db.get(Receipt, r).payload["refund_paise"]) for r, _ in res]
    assert got == shown  # step 2 matched the preview exactly
    db.rollback()


def changes_preview(db, trip_id, booking_id, now):
    from receipts.domain import changes

    return changes.preview(db, trip_id=trip_id, booking_id=booking_id, action="cancel",
                           new_quote_id=None, now=now)["preview_id"]


def test_cancel_trip_with_nothing_booked(db, now):
    trip_id = _trip(db, now)
    with pytest.raises(DomainError, match="nothing to cancel"):
        bundle.preview_cancel(db, trip_id=trip_id, now=now)
    db.rollback()


# --- itinerary, FX, plan transfers, coordinated repairs -----------------------------------


def test_itinerary_lists_days_in_order_with_local_times(db, now):
    trip_id = _booked_trip(db, now)
    out = itinerary_view.itinerary(db, trip_id)
    assert out["ok"] and out["source"] == "sample data" and len(out["days"]) >= 3
    assert "IST" in out["summary"] and "10 Feb" in out["summary"]
    assert out["nights_without_a_stay"] == []
    db.rollback()


def test_fx_is_indicative_and_never_in_receipts(db, now):
    assert fx.text(8500_00) == "≈ US$100 · €92 · £79"
    assert "Indicative only" in fx.NOTE and "rupees" in fx.NOTE
    trip_id = _booked_trip(db, now)
    for r in db.scalars(select(Receipt).where(Receipt.trip_id == trip_id)):
        assert "US$" not in str(r.payload) and "indicative" not in str(r.payload)
    db.rollback()


def test_plan_trip_adds_transfers_both_ways(db, now):
    from receipts.domain import plan

    out = plan.plan(db, origin="BOM", destination="LHR", depart="2027-01-20",
                    return_date="2027-01-24", travellers=2, nights=None, budget_rupees=900000,
                    style="balanced", now=now)
    assert out["arrival_transfers"]["results"] and out["departure_transfers"]["results"]
    assert all(r.get("direction") in (None, "to_city")
               for r in out["arrival_transfers"]["results"])
    pk = {p["package"]: p for p in out["packages"]}
    assert any("transfer" in str(p).lower() for p in pk.values())
    none = plan.plan(db, origin="BOM", destination="LHR", depart="2027-01-20",
                     return_date="2027-01-24", travellers=2, nights=None, budget_rupees=None,
                     style="balanced", now=now, include_transfers=False)
    assert "arrival_transfers" not in none
    db.rollback()


def test_find_repairs_gives_a_recommended_plan_within_budget(db, now):
    trip_id = _booked_trip(db, now)
    flight = db.scalar(select(Booking.id).where(Booking.trip_id == trip_id,
                                                Booking.kind == "flight"))
    disruptions.break_trip(db, trip_id=trip_id, booking_id=flight, kind="flight_cancelled",
                           delay_hours=None, now=now)
    out = disruptions.find_repairs(db, trip_id, now)
    plan = out.get("recommended_plan")
    assert plan and plan["steps"] and "fits_budget" in plan
    assert "Recommended" in brief.shape("find_repairs", out, None)["summary"]
    db.rollback()


# --- through the MCP layer: tools, emails, resend ----------------------------------------


async def _call(name: str, args: dict) -> dict:
    from receipts.server import mcp

    async with Client(mcp) as client:
        return (await client.call_tool(name, args)).structured_content


async def test_book_and_cancel_trip_tools_queue_one_email_per_receipt(seeded, monkeypatch):
    from sqlalchemy.orm import Session

    monkeypatch.setenv("EMAIL_MODE", "log")
    trip = (await _call("create_trip", {"budget_rupees": 400000}))["trip_id"]
    try:
        await _call("set_contact_email", {"trip_id": trip, "email": "bundle@example.com"})
        f = await _call("search_flights", {"origin": "DEL", "destination": "GOI",
                                           "date": "2027-02-14"})
        a = await _call("search_activities", {"city": "Goa", "date": "2027-02-15"})
        qids = [f["results"][0]["quote_id"], a["results"][0]["quote_id"]]
        step1 = await _call("book_trip", {"trip_id": trip, "quote_ids": qids})
        assert step1["ok"] and step1["status"] == "awaiting_confirmation"
        done = await _call("book_trip", {"trip_id": trip, "quote_ids": step1["quote_ids"],
                                         "confirmation_ids": step1["confirmation_ids"]})
        assert done["ok"] and done["status"] == "confirmed" and len(done["items"]) == 2
        assert "2 queued to b***@example.com" in done["summary"]
        again = await _call("book_trip", {"trip_id": trip, "quote_ids": step1["quote_ids"],
                                          "confirmation_ids": step1["confirmation_ids"]})
        assert again["duplicate"] is True
        with Session(seeded) as s:
            assert s.scalar(select(func.count()).select_from(EmailOutbox)
                            .where(EmailOutbox.trip_id == trip)) == 2

        it = await _call("get_itinerary", {"trip_id": trip})
        assert it["ok"] and it["days"]

        summ = await _call("get_trip_summary", {"trip_id": trip})
        assert summ["trip_total_indicative"].startswith("≈ US$")

        c1 = await _call("cancel_trip", {"trip_id": trip})
        assert c1["status"] == "preview" and "nothing cancelled yet" in c1["summary"]
        c2 = await _call("cancel_trip", {"trip_id": trip, "preview_ids": c1["preview_ids"]})
        assert c2["ok"] and c2["status"] == "cancelled" and c2["total_refund"] == c1["total_refund"]
    finally:
        await _call("reset_demo_data", {"trip_id": trip})


async def test_resend_confirmation_rules(seeded, monkeypatch):
    from sqlalchemy.orm import Session

    monkeypatch.setenv("EMAIL_MODE", "log")
    monkeypatch.setattr(mailer, "RESEND_COOLDOWN_SECONDS", 0)
    trip = (await _call("create_trip", {"budget_rupees": 200000}))["trip_id"]
    try:
        f = await _call("search_flights", {"origin": "DEL", "destination": "BOM",
                                           "date": "2027-02-16"})
        qid = f["results"][0]["quote_id"]
        one = await _call("book_item", {"trip_id": trip, "quote_id": qid})
        booked = await _call("book_item", {"trip_id": trip, "quote_id": qid,
                                           "confirmation_id": one["confirmation_id"]})
        rid = booked["receipt"]["receipt_id"]

        # No address on file: refused, nothing queued.
        out = await _call("resend_confirmation", {"trip_id": trip, "receipt_id": rid})
        assert out["ok"] is False and "no email address" in out["error"]

        await _call("set_contact_email", {"trip_id": trip, "email": "late@example.com"})
        first = await _call("resend_confirmation", {"trip_id": trip, "receipt_id": rid})
        assert first["ok"] and first["resent"] is True and first["email"]["status"] == "queued"
        # Still on its way: no second copy.
        busy = await _call("resend_confirmation", {"trip_id": trip, "receipt_id": rid})
        assert busy["ok"] and busy["resent"] is False
        mailer.process_once(seeded)
        second = await _call("resend_confirmation", {"trip_id": trip, "receipt_id": rid})
        assert second["resent"] is True and second["resends_left"] == 0
        mailer.process_once(seeded)
        third = await _call("resend_confirmation", {"trip_id": trip, "receipt_id": rid})
        assert third["ok"] is False and "limit" in third["error"]

        # The creation receipt has no email; another trip's receipt is not found.
        with Session(seeded) as s:
            created = s.scalar(select(Receipt.id).where(Receipt.trip_id == trip,
                                                        Receipt.seq == 1))
        bad = await _call("resend_confirmation", {"trip_id": trip, "receipt_id": created})
        assert bad["ok"] is False
        with Session(seeded) as s:
            rows = s.scalars(select(EmailOutbox).where(EmailOutbox.trip_id == trip)).all()
            assert sorted(r.template for r in rows) == ["resend1", "resend2"]
            assert all(r.status == "logged" for r in rows)
            row = rows[0]
            subject, text_body, _ = mailer.render(s, row)
            assert "(copy)" in subject and "SIMULATED" in text_body
            assert "late@example.com" not in text_body
            # Resends write no receipt: the chain is unchanged and still verifies.
            assert rc.verify(s, rid)["valid"]
    finally:
        await _call("reset_demo_data", {"trip_id": trip})


def test_destination_recommendations_fit_travel_time_and_trip_length():
    from datetime import datetime

    from receipts.config import IST
    from receipts.domain import destination

    now = datetime(2026, 12, 7, 12, 0, tzinfo=IST)
    out = destination.info("Dubai", now, nights=3)
    recs = out["worth_adding"]
    assert recs and all(r["fits"] in ("day trip", "1-2 nights") for r in recs)
    assert recs[0]["city"] == "Abu Dhabi" and recs[0]["fits"] == "day trip"
    assert "Sheikh Zayed" in recs[0]["highlight"]  # a real landmark, not a generic name
    assert "times are estimates" in out["worth_adding_basis"]
    assert "Sample data" in out["summary"] and "distances are real" in out["summary"]
    short = destination.info("Paris", now, nights=2)
    assert all(r["fits"] == "day trip" for r in short["worth_adding"])
    assert all(r["about_hours"] <= 2.5 for r in short["worth_adding"])
