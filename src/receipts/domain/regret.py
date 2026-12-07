"""The 60-minute regret window and the cancellation terms built on it (D40).

Nothing new is stored. Whether a booking has a window is worked out from rows that already
exist:
- its creating receipt is a "book" (bookings made by change_booking get no window)
- its booking time (`bookings.created_at`, set to the booking's `now`)
- the consumed previews whose refund basis was the regret window, which give the per-trip
  count and the once-per-item rule

The window is used only when it beats the 48-hour policy. If the policy already refunds in
full, a cancellation doesn't use up one of the trip's 3 regret refunds.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from receipts.domain.formatting import ist
from receipts.domain.policy import (
    REGRET_MAX_PER_TRIP, REGRET_WINDOW, Refund, full_terms, refund_for, regret_refund,
)
from receipts.models import Booking, BookingLine, Preview, Receipt, TripItem

TYPE = "regret_window"


@dataclass(frozen=True)
class Window:
    until: datetime | None
    note: str


def _refunded_under_regret(trip_id: str):
    return select(Preview.target_booking_id).where(
        Preview.trip_id == trip_id, Preview.consumed_at.is_not(None),
        Preview.action.in_(("change", "cancel")),
        Preview.payload["refund_basis"]["type"].astext == TYPE)


def used(session: Session, trip_id: str) -> int:
    return int(session.scalar(select(func.count()).select_from(
        _refunded_under_regret(trip_id).subquery())) or 0)


def _item_used(session: Session, trip_id: str, inv_ids: list[str],
               before: datetime | None) -> bool:
    q = (select(BookingLine.booking_id)
         .join(Booking, Booking.id == BookingLine.booking_id)
         .where(Booking.trip_id == trip_id,
                Booking.id.in_(_refunded_under_regret(trip_id)),
                BookingLine.inventory_id.in_(inv_ids)))
    if before is not None:
        q = q.where(Booking.created_at < before)
    return session.scalar(q.limit(1)) is not None


def _left(session: Session, trip_id: str) -> int:
    return max(0, REGRET_MAX_PER_TRIP - used(session, trip_id))


def for_new_booking(session: Session, trip_id: str, inv_ids: list[str], now: datetime) -> Window:
    if _item_used(session, trip_id, inv_ids, None):
        return Window(None, "Not offered: this item was already cancelled under the regret "
                            "window on this trip.")
    left = _left(session, trip_id)
    if left == 0:
        return Window(None, f"Not offered: this trip has used all {REGRET_MAX_PER_TRIP} "
                            "regret-window refunds.")
    until = now + REGRET_WINDOW
    return Window(until, f"Full refund if cancelled by {ist(until)} (60 minutes after "
                         f"booking), as long as it hasn't started; {left} of "
                         f"{REGRET_MAX_PER_TRIP} regret-window refunds left on this trip.")


def for_booking(session: Session, booking: Booking) -> Window:
    booked_by_book_item = session.scalar(
        select(Receipt.id).where(Receipt.booking_id == booking.id, Receipt.action == "book")
        .limit(1)) is not None
    if not booked_by_book_item:
        return Window(None, "No regret window: this booking was made by change_booking.")
    inv_ids = list(session.scalars(select(BookingLine.inventory_id)
                                   .where(BookingLine.booking_id == booking.id)))
    if _item_used(session, booking.trip_id, inv_ids, booking.created_at):
        return Window(None, "No regret window: this item had already been cancelled under the "
                            "regret window on this trip.")
    until = booking.created_at + REGRET_WINDOW
    return Window(until, f"Full refund if cancelled by {ist(until)} (60 minutes after booking), "
                         "as long as it hasn't started.")


def apply(session: Session, booking: Booking, item: TripItem, now: datetime, refund: Refund,
          basis: dict[str, Any]) -> tuple[Refund, dict[str, Any]]:
    """Use the regret window if it beats the 48-hour-policy result (disruptions come first)."""
    if basis["type"] != "policy" or refund.percent >= 100 or now >= item.starts_at:
        return refund, basis
    w = for_booking(session, booking)
    if w.until is None or now > w.until or _left(session, booking.trip_id) == 0:  # inclusive
        return refund, basis
    total = int(booking.total_paise)
    minutes = max(0, int((now - booking.created_at).total_seconds() // 60))
    when = ("Just after booking" if minutes < 1 else
            f"{minutes} minute{'s' if minutes != 1 else ''} after booking")
    text = (f"{when}, within the 60-minute regret window: full "
            f"refund (the 48-hour policy alone gives {refund.percent}%)")
    return regret_refund(total, booking.created_at, now), {
        "type": TYPE, "disruption_id": basis.get("disruption_id"), "text": text}


# --- the terms block -----------------------------------------------------------------


def new_booking_terms(session: Session, trip_id: str, inv_ids: list[str], total_paise: int,
                      starts_at: datetime, now: datetime) -> dict[str, Any]:
    """Terms for something about to be booked now (the confirmation step and the receipt)."""
    w = for_new_booking(session, trip_id, inv_ids, now)
    refund = refund_for(total_paise, starts_at, now)
    basis = "standard 48-hour policy"
    if w.until is not None and refund.percent < 100 and now < starts_at:
        refund = regret_refund(total_paise, now, now)
        basis = "regret window: full refund within 60 minutes of booking"
    return full_terms(total_paise, starts_at, now, regret_until=w.until, regret_note=w.note,
                      refund=refund, basis_text=basis, tz=start_tz(session, inv_ids))


def start_tz(session: Session, inv_ids: list[str]) -> str:
    """Where an item starts: a flight's origin, otherwise its city (D56)."""
    from receipts.domain.cities import BY_CODE
    from receipts.models import Inventory

    row = session.execute(select(Inventory.city_code, Inventory.origin_code)
                          .where(Inventory.id.in_(inv_ids)).order_by(Inventory.starts_at)
                          .limit(1)).first()
    code = (row.origin_code or row.city_code) if row else None
    c = BY_CODE.get(code or "")
    return c.tz if c else "Asia/Kolkata"


def booking_terms(session: Session, booking: Booking, item: TripItem,
                  now: datetime) -> dict[str, Any]:
    """Terms for an existing booking, as they stand now (get_trip_summary)."""
    from receipts.domain import disruptions

    refund, basis = disruptions.refund_basis(session, booking.trip_id, booking, item, now)
    w = for_booking(session, booking)
    left = _left(session, booking.trip_id)
    until = w.until if left > 0 else None
    note = w.note
    if w.until is not None:
        note += (" The window has ended." if now > w.until else
                 f" {left} of {REGRET_MAX_PER_TRIP} regret-window refunds left on this trip.")
    inv_ids = list(session.scalars(select(BookingLine.inventory_id)
                                   .where(BookingLine.booking_id == booking.id)))
    out = full_terms(int(booking.total_paise), item.starts_at, now, regret_until=until,
                     regret_note=note, refund=refund,
                     basis_text=f"If cancelled now: {basis['text']}",
                     tz=start_tz(session, inv_ids))
    if basis["type"] in ("provider_disruption", "provider_delay", "knock_on"):
        out["free_cancellation_until"] = (f"while disruption {basis['disruption_id']} is "
                                          "unrepaired")
    return out
