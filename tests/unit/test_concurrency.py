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
    barrier = threading.Barrier(len(jobs))
    results: list[tuple[str, str]] = [None] * len(jobs)  # type: ignore[list-item]

    def run(i, trip_id, quote_id):
        barrier.wait()
        with Session(seeded) as s:
            try:
                with s.begin():
                    rid, dup = booking.book(s, trip_id=trip_id, quote_id=quote_id, now=now)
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
