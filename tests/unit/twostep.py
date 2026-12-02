"""book_item is two steps (D40): request a confirmation, then book with it.

Tests that only need something booked use confirm_and_book; tests of the steps themselves
call booking.request_confirmation and booking.book directly.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import Session

from receipts.domain import booking


def confirm_and_book(session: Session, *, trip_id: str, quote_id: str,
                     now: datetime) -> tuple[str, bool]:
    first = booking.request_confirmation(session, trip_id=trip_id, quote_id=quote_id, now=now)
    if "duplicate_receipt_id" in first:
        return first["duplicate_receipt_id"], True
    assert first["status"] == "awaiting_confirmation" and first["booked"] is False
    return booking.book(session, trip_id=trip_id, quote_id=quote_id,
                        confirmation_id=first["confirmation_id"], now=now)
