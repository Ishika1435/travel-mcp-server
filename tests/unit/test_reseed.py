"""The global reseed CLI (D6, D18) on CI Postgres: it must leave a working server behind.

This truncates every table in the CI database, then reloads the same deterministic
inventory, so later tests see the data they always do. It never holds an open session
while the reseed runs, or the TRUNCATE would wait on its own lock.
"""

from __future__ import annotations

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from receipts import reseed
from receipts.domain import receipts as rc
from receipts.domain import reset, search, trips
from receipts.domain.cities import CITIES
from receipts.models import Booking, City, Inventory, Quote, Receipt, Trip
from receipts.seed import generate, seed_if_needed, summary
from twostep import confirm_and_book


def _counts(engine) -> dict[str, int]:
    with Session(engine) as s:
        return {
            "trips": s.scalar(select(func.count()).select_from(Trip)),
            "bookings": s.scalar(select(func.count()).select_from(Booking)),
            "receipts": s.scalar(select(func.count()).select_from(Receipt)),
            "quotes": s.scalar(select(func.count()).select_from(Quote)),
            "cities": s.scalar(select(func.count()).select_from(City)),
            "inventory": s.scalar(select(func.count()).select_from(Inventory)),
        }


def test_reseed_wipes_trips_restores_inventory_and_booking_still_works(seeded, now):
    # A trip with a booking exists before the reseed.
    with Session(seeded) as s:
        rid = trips.create(s, budget_rupees=60000, travellers=1, home_city=None,
                           label="before reseed", preferences=None, now=now)
        old_trip = s.get(Receipt, rid).trip_id
        q = search.search_flights(s, origin="DEL", destination="BOM", date="2027-02-10",
                                  passengers=1, max_price_rupees=None, sort_by="price",
                                  limit=1, now=now)["results"][0]
        confirm_and_book(s, trip_id=old_trip, quote_id=q["quote_id"], now=now)
        s.commit()
    assert _counts(seeded)["bookings"] >= 1

    # Without --yes it refuses and deletes nothing.
    before = _counts(seeded)
    assert reseed.main([]) == 1
    assert _counts(seeded) == before

    assert reseed.main(["--yes"]) == 0

    rows = generate()
    after = _counts(seeded)
    assert after["trips"] == after["bookings"] == after["receipts"] == after["quotes"] == 0
    assert after["cities"] == len(CITIES) >= 500  # D49: places.csv, legacy ten included
    assert after["inventory"] == len(rows)
    with Session(seeded) as s:
        by_kind = dict(s.execute(select(Inventory.kind, func.count())
                                 .group_by(Inventory.kind)).all())
        assert s.get(Trip, old_trip) is None
        # Capacity is back to full everywhere: nothing still held by the deleted booking.
        assert s.scalar(select(func.count()).select_from(Inventory)
                        .where(Inventory.capacity_left != Inventory.capacity_total)) == 0
    want = summary(rows)
    assert by_kind == {k: want[k] for k in ("flight", "stay", "activity")}

    # The next server start sees the checksum and leaves the inventory alone.
    with Session(seeded) as s:
        assert seed_if_needed(s)["action"] == "skipped"
        s.commit()

    # A fresh trip and a two-step booking work, and the receipts verify.
    with Session(seeded) as s:
        rid = trips.create(s, budget_rupees=60000, travellers=1, home_city=None,
                           label="after reseed", preferences=None, now=now)
        trip_id = s.get(Receipt, rid).trip_id
        q = search.search_flights(s, origin="DEL", destination="BOM", date="2027-02-10",
                                  passengers=1, max_price_rupees=None, sort_by="price",
                                  limit=1, now=now)["results"][0]
        booked, dup = confirm_and_book(s, trip_id=trip_id, quote_id=q["quote_id"], now=now)
        assert dup is False
        assert rc.verify(s, rid)["valid"] and rc.verify(s, booked)["valid"]
        s.commit()
    with Session(seeded) as s:  # give the seat back, then remove the trip
        reset.reset(s, trip_id, now)
        s.execute(delete(Trip).where(Trip.id == trip_id))
        s.commit()
