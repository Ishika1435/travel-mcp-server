"""reset_demo_data(trip_id): reset exactly one trip and nothing else (D6, D28).

Every statement below is filtered by the one trip_id it was given. Ids that are not a
single well-formed trip id ('all', '*', '%', empty, lists) are refused before any query.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from receipts.domain import capacity, trips
from receipts.domain import receipts as rc
from receipts.domain.ledger import totals
from receipts.errors import DomainError
from receipts.models import (
    Booking, BookingLine, Disruption, LedgerEntry, Preview, Receipt, TripItem,
)

TRIP_ID = re.compile(r"trp_[A-Za-z0-9_-]{22}")


def check_trip_id(trip_id: Any) -> str:
    if not isinstance(trip_id, str) or not TRIP_ID.fullmatch(trip_id.strip()):
        raise DomainError(
            f"reset_demo_data only resets one trip, given by its exact trip_id (trp_ followed by "
            f"22 characters). '{trip_id}' is not a trip_id, so nothing was reset. There is no "
            "way to reset all trips from here.",
            ["If the user asked to reset everything, reset only their current trip by passing "
             "its trip_id, and tell them only that trip was reset",
             "To start completely fresh, call create_trip for a new trip"],
        )
    return trip_id.strip()


def reset(session: Session, trip_id: str, now: datetime) -> tuple[str, dict[str, int]]:
    tid = check_trip_id(trip_id)
    with session.begin_nested():
        session.execute(text("SET LOCAL lock_timeout = '2s'"))
        trip = trips.lock(session, tid)

        held = session.execute(
            select(BookingLine.inventory_id, func.sum(BookingLine.units))
            .join(Booking, Booking.id == BookingLine.booking_id)
            .where(Booking.trip_id == tid, Booking.status.in_(("confirmed", "disrupted")))
            .group_by(BookingLine.inventory_id)
        ).all()
        capacity.apply(session, capacity.net(release=[(i, int(u)) for i, u in held]))

        # The old chain is deleted below (demo tool), so the new receipt #1 records where it
        # ended, inside its hashed payload (D28).
        last = session.execute(
            select(Receipt.seq, Receipt.hash, Receipt.payload["issued_at"].astext)
            .where(Receipt.trip_id == tid).order_by(Receipt.seq.desc()).limit(1)
        ).first()
        previous_chain = {
            "length": int(session.scalar(select(func.count()).select_from(Receipt)
                                         .where(Receipt.trip_id == tid))),
            "last_seq": int(last[0]) if last else 0,
            "last_hash": last[1] if last else rc.genesis_hash(tid),
            "last_issued_at": last[2] if last else None,
            "reset_at": rc.iso(rc.db_now(session)),
        }

        counts = {
            "bookings": session.scalar(select(func.count()).select_from(Booking)
                                       .where(Booking.trip_id == tid)),
            "receipts": session.scalar(select(func.count()).select_from(Receipt)
                                       .where(Receipt.trip_id == tid)),
            "ledger_entries": session.scalar(select(func.count()).select_from(LedgerEntry)
                                             .where(LedgerEntry.trip_id == tid)),
            "units_released": sum(int(u) for _, u in held),
        }
        trip_bookings = select(Booking.id).where(Booking.trip_id == tid)
        session.execute(delete(Disruption).where(Disruption.trip_id == tid))
        session.execute(delete(Preview).where(Preview.trip_id == tid))
        from receipts.domain import mailer  # D51: forget the address; outbox rows go with
        mailer.remove_for_trip(session, tid)  # the receipts they belong to (ON DELETE CASCADE)
        session.execute(delete(LedgerEntry).where(LedgerEntry.trip_id == tid))
        session.execute(delete(Receipt).where(Receipt.trip_id == tid))
        session.execute(delete(TripItem).where(TripItem.trip_id == tid))
        session.execute(delete(BookingLine).where(BookingLine.booking_id.in_(trip_bookings)))
        session.execute(delete(Booking).where(Booking.trip_id == tid))

        trip.version = 1
        trip.status = "active"
        trip.updated_at = func.now()
        session.flush()
        receipt_id = rc.new_receipt_id()
        rc.issue(session, trip_id=tid, receipt_id=receipt_id, action="reset_demo_data",
                 booking_id=None, body={
                     "trip": {"budget_paise": int(trip.budget_paise),
                              "preferences": trip.preferences, "status": trip.status,
                              "version": 1},
                     "reset": {k: int(v) for k, v in counts.items()},
                     "previous_chain": previous_chain,
                     "ledger": [],
                     "totals": totals(session, tid).as_payload(),
                     "trip_version": 1,
                 })
    return receipt_id, counts


DEMO_ONLY = ("reset_demo_data is a demo-only tool. It deletes this trip's old receipts, so they "
             "can no longer be verified; the reset itself is recorded as receipt #1 of the new "
             "chain, which stores the old chain's length and last hash.")


def reply(session: Session, receipt_id: str, counts: dict[str, int]) -> dict[str, Any]:
    from receipts.domain.booking import receipt_line, receipt_view
    from receipts.domain.receipt_text import receipt_text

    r = session.get(Receipt, receipt_id)
    tot = totals(session, r.trip_id)
    prev = r.payload["previous_chain"]
    return {
        "ok": True,
        "trip_id": r.trip_id,
        "message": (f"Trip {r.trip_id} is reset: {counts['bookings']} booking(s) removed and "
                    f"{counts['units_released']} seat(s), room(s) or spot(s) given back. The "
                    "budget and preferences are kept. No other trip was touched."),
        "scope": ("Only this one trip was reset. There is no way to reset all trips from here, "
                  "and other trips are never affected."),
        "demo_only": DEMO_ONLY,
        "previous_chain": {"receipts": prev["length"], "last_hash": prev["last_hash"]},
        "removed": counts,
        "receipt": receipt_view(r),
        "receipt_line": receipt_line(r.id, r.seq),
        "receipt_text": receipt_text(session, r.id),
        "next_step": ("Tell the user that only this trip was reset (if they asked to reset "
                      "everything, explain that resetting all trips isn't possible here), that "
                      "reset is a demo-only tool, and that the reset is recorded as receipt #1 "
                      "of the new chain. Show receipt_text to the user as the receipt. The trip "
                      "is empty again: search and book as if it were new."),
        "changed": f"Reset trip {r.trip_id} to empty.",
        "trip_total": tot.display()["trip_total"],
        "remaining_budget": tot.display()["remaining_budget"],
    }
