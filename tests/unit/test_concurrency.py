"""D9/D21 under real concurrency: separate connections, committed transactions.

These tests commit, so they clean up after themselves (trips cascade to bookings,
receipts and ledger; capacity and quotes are restored).
"""

from __future__ import annotations

import threading
from datetime import timedelta

import pytest
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from twostep import confirm_and_book
from receipts.domain import booking, search, trips
from receipts.errors import DomainError
from receipts.models import Booking, BookingLine, Inventory, Quote, Receipt, Trip


@pytest.fixture
def scarce_flight(seeded, now):
    """A future flight forced down to exactly one seat; restored afterwards."""
    with Session(seeded) as s:
        inv = s.scalar(select(Inventory).where(
            Inventory.kind == "flight", Inventory.origin_code == "DEL",
            Inventory.city_code == "BLR", Inventory.id.like("%-20270210")).limit(1))
        original = inv.capacity_left
        s.execute(update(Inventory).where(Inventory.id == inv.id).values(capacity_left=1))
        s.commit()
        info = {"id": inv.id, "title": inv.title}
    created: dict[str, list[str]] = {"trips": [], "quotes": []}
    yield info, created
    with Session(seeded) as s:
        s.execute(delete(Trip).where(Trip.id.in_(created["trips"])))
        s.execute(delete(Quote).where(Quote.id.in_(created["quotes"])))
        s.execute(update(Inventory).where(Inventory.id == info["id"])
                  .values(capacity_left=original))
        s.commit()


def _trip_with_quote(seeded, now, title, created):
    with Session(seeded) as s:
        rid = trips.create(s, budget_rupees=50000, travellers=1, home_city=None, label=None,
                           preferences=None, now=now)
        trip_id = s.get(Receipt, rid).trip_id
        out = search.search_flights(s, origin="DEL", destination="BLR", date="2027-02-10",
                                    passengers=1, max_price_rupees=None, sort_by="price",
                                    limit=20, now=now)
        quote_id = next(r["quote_id"] for r in out["results"] if r["flight"] == title)
        s.commit()
    created["trips"].append(trip_id)
    created["quotes"].extend(r["quote_id"] for r in out["results"])
    return trip_id, quote_id


def _race(seeded, now, jobs):
    """Step 1 (D40) runs first for each caller, in its own transaction, as the separate tool
    call it is; then every caller's step 2 races."""
    confirmations = []
    for trip_id, quote_id in jobs:
        with Session(seeded) as s:
            with s.begin():
                first = booking.request_confirmation(s, trip_id=trip_id, quote_id=quote_id,
                                                     now=now)
        confirmations.append(first["confirmation_id"])
    barrier = threading.Barrier(len(jobs))
    results: list[tuple[str, str]] = [None] * len(jobs)  # type: ignore[list-item]

    def run(i, trip_id, quote_id):
        barrier.wait()
        with Session(seeded) as s:
            try:
                with s.begin():
                    rid, dup = booking.book(s, trip_id=trip_id, quote_id=quote_id,
                                            confirmation_id=confirmations[i], now=now)
                results[i] = ("dup" if dup else "booked", rid)
            except DomainError as e:
                results[i] = ("error", e.message)

    threads = [threading.Thread(target=run, args=(i, t, q)) for i, (t, q) in enumerate(jobs)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    return results


def test_eight_trips_race_for_the_last_seat(seeded, now, scarce_flight):
    info, created = scarce_flight
    jobs = [_trip_with_quote(seeded, now, info["title"], created) for _ in range(8)]
    results = _race(seeded, now, jobs)

    booked = [r for r in results if r[0] == "booked"]
    sold_out = [r for r in results if r[0] == "error" and r[1].startswith("Sold out")]
    assert len(booked) == 1, results
    assert len(sold_out) == 7, results
    with Session(seeded) as s:
        assert s.scalar(select(Inventory.capacity_left).where(Inventory.id == info["id"])) == 0
        assert s.scalar(select(func.count()).select_from(BookingLine)
                        .where(BookingLine.inventory_id == info["id"])) == 1


def test_same_quote_sent_five_times_at_once_books_once(seeded, now, scarce_flight):
    info, created = scarce_flight
    trip_id, quote_id = _trip_with_quote(seeded, now, info["title"], created)
    results = _race(seeded, now, [(trip_id, quote_id)] * 5)

    kinds = sorted(r[0] for r in results)
    assert kinds == ["booked", "dup", "dup", "dup", "dup"], results
    assert len({r[1] for r in results}) == 1  # every caller got the same receipt id
    with Session(seeded) as s:
        assert s.scalar(select(func.count()).select_from(Booking)
                        .where(Booking.trip_id == trip_id)) == 1
        assert s.scalar(select(Inventory.capacity_left).where(Inventory.id == info["id"])) == 0


def test_same_confirmation_sent_five_times_at_once_books_once(seeded, now, scarce_flight):
    """D40: the user said yes once; five retries of step 2 race. One booking, one receipt."""
    info, created = scarce_flight
    trip_id, quote_id = _trip_with_quote(seeded, now, info["title"], created)
    with Session(seeded) as s:
        cf = booking.request_confirmation(s, trip_id=trip_id, quote_id=quote_id,
                                          now=now)["confirmation_id"]
        s.commit()
    barrier = threading.Barrier(5)
    results: list = [None] * 5

    def run(i):
        barrier.wait()
        with Session(seeded) as s:
            try:
                with s.begin():
                    rid, dup = booking.book(s, trip_id=trip_id, quote_id=quote_id,
                                            confirmation_id=cf, now=now)
                results[i] = ("dup" if dup else "booked", rid)
            except DomainError as e:
                results[i] = ("error", e.message)

    threads = [threading.Thread(target=run, args=(i,)) for i in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert sorted(r[0] for r in results) == ["booked", "dup", "dup", "dup", "dup"], results
    assert len({r[1] for r in results}) == 1
    with Session(seeded) as s:
        assert s.scalar(select(func.count()).select_from(Booking)
                        .where(Booking.trip_id == trip_id)) == 1
        assert s.scalar(select(Inventory.capacity_left).where(Inventory.id == info["id"])) == 0


# --- S4: concurrent approvals ------------------------------------------------------

from receipts.domain import changes  # noqa: E402
from receipts.models import LedgerEntry, Preview  # noqa: E402


@pytest.fixture
def route_day(seeded):
    """Snapshot and restore every DEL->BLR flight on 10 Feb 2027; collect trips to delete."""
    with Session(seeded) as s:
        rows = s.execute(select(Inventory.id, Inventory.title, Inventory.capacity_left).where(
            Inventory.kind == "flight", Inventory.origin_code == "DEL",
            Inventory.city_code == "BLR", Inventory.id.like("%-20270210"))
            .order_by(Inventory.id)).all()
    created: dict[str, list[str]] = {"trips": [], "quotes": []}
    yield rows, created
    with Session(seeded) as s:
        s.execute(delete(Trip).where(Trip.id.in_(created["trips"])))
        s.execute(delete(Quote).where(Quote.id.in_(created["quotes"])))
        for r in rows:
            s.execute(update(Inventory).where(Inventory.id == r.id)
                      .values(capacity_left=r.capacity_left))
        s.commit()


def _run_all(jobs):
    barrier = threading.Barrier(len(jobs))
    results = [None] * len(jobs)

    def run(i, job):
        barrier.wait()
        try:
            results[i] = job()
        except DomainError as e:
            results[i] = ("error", e.message)

    threads = [threading.Thread(target=run, args=(i, j)) for i, j in enumerate(jobs)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    return results


def _approve_job(seeded, now, trip_id, preview_id, action):
    def job():
        with Session(seeded) as s:
            with s.begin():
                rid, dup = changes.approve(s, trip_id=trip_id, preview_id=preview_id,
                                           action=action, now=now)
        return ("dup" if dup else "done", rid)
    return job


def _book_job(seeded, now, trip_id, quote_id):
    def job():
        with Session(seeded) as s:
            with s.begin():
                rid, dup = confirm_and_book(s, trip_id=trip_id, quote_id=quote_id, now=now)
        return ("dup" if dup else "booked", rid)
    return job


def _booked(seeded, now, created, title):
    trip_id, quote_id = _trip_with_quote(seeded, now, title, created)
    with Session(seeded) as s:
        with s.begin():
            rid, _ = confirm_and_book(s, trip_id=trip_id, quote_id=quote_id, now=now)
        booking_id = s.get(Receipt, rid).booking_id
    return trip_id, booking_id


def _preview(seeded, now, trip_id, booking_id, action, new_quote_id=None):
    with Session(seeded) as s:
        with s.begin():
            out = changes.preview(s, trip_id=trip_id, booking_id=booking_id, action=action,
                                  new_quote_id=new_quote_id, now=now)
    return out["preview_id"]


def test_same_preview_approved_four_times_at_once(seeded, now, route_day):
    rows, created = route_day
    trip_id, bk = _booked(seeded, now, created, rows[0].title)
    pid = _preview(seeded, now, trip_id, bk, "cancel")
    results = _run_all([_approve_job(seeded, now, trip_id, pid, "cancel")] * 4)
    assert sorted(r[0] for r in results) == ["done", "dup", "dup", "dup"], results
    assert len({r[1] for r in results}) == 1
    with Session(seeded) as s:
        assert s.scalar(select(func.count()).select_from(LedgerEntry).where(
            LedgerEntry.trip_id == trip_id, LedgerEntry.entry_type == "refund")) == 1
        assert s.scalar(select(Inventory.capacity_left).where(Inventory.id == rows[0].id)) \
            == rows[0].capacity_left


def test_two_previews_approved_at_once_one_goes_stale(seeded, now, route_day):
    rows, created = route_day
    trip_id, bk = _booked(seeded, now, created, rows[0].title)
    _, new_quote = _trip_with_quote(seeded, now, rows[1].title, created)
    p_cancel = _preview(seeded, now, trip_id, bk, "cancel")
    p_change = _preview(seeded, now, trip_id, bk, "change", new_quote)
    results = _run_all([_approve_job(seeded, now, trip_id, p_cancel, "cancel"),
                        _approve_job(seeded, now, trip_id, p_change, "change")])
    done = [r for r in results if r[0] == "done"]
    stale = [r for r in results if r[0] == "error" and "out of date" in r[1]]
    assert len(done) == 1 and len(stale) == 1, results
    with Session(seeded) as s:
        used = s.scalar(select(func.count()).select_from(Preview).where(
            Preview.trip_id == trip_id, Preview.action != "book",
            Preview.consumed_at.is_not(None)))
        assert used == 1


def test_change_and_another_trips_booking_race_for_last_seat(seeded, now, route_day):
    rows, created = route_day
    a, b = rows[0], rows[1]
    trip_x, bk_x = _booked(seeded, now, created, a.title)
    _, quote_for_x = _trip_with_quote(seeded, now, b.title, created)
    trip_y, quote_for_y = _trip_with_quote(seeded, now, b.title, created)
    pid = _preview(seeded, now, trip_x, bk_x, "change", quote_for_x)
    with Session(seeded) as s:
        s.execute(update(Inventory).where(Inventory.id == b.id).values(capacity_left=1))
        s.commit()

    results = _run_all([_approve_job(seeded, now, trip_x, pid, "change"),
                        _book_job(seeded, now, trip_y, quote_for_y)])
    winners = [r for r in results if r[0] in ("done", "booked")]
    losers = [r for r in results if r[0] == "error" and r[1].startswith("Sold out")]
    assert len(winners) == 1 and len(losers) == 1, results
    with Session(seeded) as s:
        assert s.scalar(select(Inventory.capacity_left).where(Inventory.id == b.id)) == 0
        held_b = s.scalar(select(func.count()).select_from(BookingLine).join(
            Booking, Booking.id == BookingLine.booking_id).where(
            BookingLine.inventory_id == b.id, Booking.status == "confirmed"))
        assert held_b == 1
        if winners[0][0] == "booked":  # the change lost: X keeps flight A
            assert s.get(Booking, bk_x).status == "confirmed"


# --- S5: repairs and break_my_trip under concurrency (D38) -------------------------------

from receipts.domain import disruptions  # noqa: E402
from receipts.models import Disruption  # noqa: E402


def _break(seeded, now, trip_id, booking_id, kind="flight_cancelled"):
    with Session(seeded) as s:
        with s.begin():
            rid, dup = disruptions.break_trip(s, trip_id=trip_id, booking_id=booking_id,
                                              kind=kind, delay_hours=None, now=now)
    return ("dup" if dup else "broken", rid)


def _break_job(seeded, now, trip_id, booking_id):
    return lambda: _break(seeded, now, trip_id, booking_id)


def test_two_repairs_of_the_same_disruption_one_goes_stale(seeded, now, route_day):
    rows, created = route_day
    trip_id, bk = _booked(seeded, now, created, rows[0].title)
    _break(seeded, now, trip_id, bk)
    _, q1 = _trip_with_quote(seeded, now, rows[1].title, created)
    _, q2 = _trip_with_quote(seeded, now, rows[2].title, created)
    p1 = _preview(seeded, now, trip_id, bk, "change", q1)
    p2 = _preview(seeded, now, trip_id, bk, "change", q2)
    results = _run_all([_approve_job(seeded, now, trip_id, p1, "change"),
                        _approve_job(seeded, now, trip_id, p2, "change")])
    done = [r for r in results if r[0] == "done"]
    stale = [r for r in results if r[0] == "error" and "out of date" in r[1]]
    assert len(done) == 1 and len(stale) == 1, results
    with Session(seeded) as s:
        assert s.scalar(select(func.count()).select_from(LedgerEntry).where(
            LedgerEntry.trip_id == trip_id, LedgerEntry.entry_type == "refund")) == 1
        assert s.scalar(select(func.count()).select_from(Booking).where(
            Booking.trip_id == trip_id, Booking.status == "confirmed")) == 1
        closed = s.scalars(select(Disruption.repair_summary).where(
            Disruption.trip_id == trip_id)).all()
        assert closed == [{"receipt_id": done[0][1], "item_id": closed[0]["item_id"]}]


def test_break_racing_an_open_preview_leaves_it_stale_or_refused(seeded, now, route_day):
    rows, created = route_day
    trip_id, bk = _booked(seeded, now, created, rows[0].title)
    pid = _preview(seeded, now, trip_id, bk, "cancel")
    results = _run_all([_break_job(seeded, now, trip_id, bk),
                        _approve_job(seeded, now, trip_id, pid, "cancel")])
    brk, appr = results
    if brk[0] == "broken":  # break went first: the preview must come back stale
        assert appr[0] == "error" and "out of date" in appr[1], results
        with Session(seeded) as s:
            assert s.get(Preview, pid).consumed_at is None
            assert s.get(Booking, bk).status == "disrupted"
    else:  # the cancel went first: nothing is left to break
        assert appr[0] == "done" and brk[0] == "error" and "already cancelled" in brk[1], results
    # Either way, exactly one of the two writes happened.
    with Session(seeded) as s:
        assert s.scalar(select(func.count()).select_from(Receipt)
                        .where(Receipt.trip_id == trip_id)) == 3
