"""book_item (D9, D10, D21, D22).

One transaction: lock trip -> idempotency check -> quote check -> already-booked check ->
atomic capacity per line -> booking, lines, trip item, ledger charge -> receipt built
from re-read rows. The whole write runs in a savepoint, so a sold-out line undoes any
earlier lines (e.g. the first nights of a stay).
"""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from receipts.domain import capacity, itinerary
from receipts.domain import quotes as quote_mod
from receipts.domain import receipts as rc
from receipts.domain import trips
from receipts.domain.cities import BY_CODE
from receipts.domain.formatting import day_label, inr, ist
from receipts.domain.ledger import totals
from receipts.errors import DomainError
from receipts.config import IST, receipt_page_url
from receipts.models import (
    Booking, BookingLine, Inventory, LedgerEntry, Quote, QuoteLine, Receipt, Trip, TripItem,
)

MAX_ITEMS = 50  # D6
UNIT_NOUN = {"flight": "seat", "stay": "room", "activity": "spot"}
SEARCH_TOOL = {"flight": "search_flights", "stay": "search_stays", "activity": "search_activities"}


def _id(prefix: str) -> str:
    return prefix + secrets.token_urlsafe(9)


def _busy() -> DomainError:
    return DomainError(
        "The server is busy finishing another change to this trip. Nothing was booked.",
        ["Wait a moment and call book_item again with the same quote_id (it is safe to retry)",
         "Call get_trip_summary to see the trip as it is now"],
    )


def book(session: Session, *, trip_id: str, quote_id: str, now: datetime) -> tuple[str, bool]:
    """Book a quote into a trip. Returns (receipt_id, duplicate)."""
    try:
        with session.begin_nested():
            session.execute(text("SET LOCAL lock_timeout = '2s'"))
            return _book(session, trip_id=trip_id, quote_id=(quote_id or "").strip(), now=now)
    except OperationalError as e:
        if getattr(e.orig, "sqlstate", None) in ("55P03", "57014"):  # lock / statement timeout
            raise _busy() from None
        raise


def _book(session: Session, *, trip_id: str, quote_id: str, now: datetime) -> tuple[str, bool]:
    trip = trips.lock(session, trip_id)

    # Idempotency first (D21): a retry gets the original receipt even if the quote expired.
    existing = session.scalar(
        select(Booking).where(Booking.trip_id == trip.id, Booking.quote_id == quote_id)
    )
    if existing is not None:
        # The receipt that created it: a book, or the change that brought this quote in.
        rid = session.scalar(select(Receipt.id).where(Receipt.booking_id == existing.id)
                             .order_by(Receipt.seq).limit(1))
        return rid, True

    if trip.status != "active":
        raise DomainError(f"Trip {trip.id} is closed, so nothing new can be booked on it.",
                          ["Call create_trip to start a new trip",
                           "Call get_trip_summary to see what this trip holds"])

    quote = quote_mod.get_valid_quote(session, quote_id, now)
    lines = session.scalars(
        select(QuoteLine).where(QuoteLine.quote_id == quote.id).order_by(QuoteLine.inventory_id)
    ).all()
    inv_ids = [l.inventory_id for l in lines]

    clash = session.execute(
        select(Booking.id, Inventory.title, Inventory.starts_at)
        .join(BookingLine, BookingLine.booking_id == Booking.id)
        .join(Inventory, Inventory.id == BookingLine.inventory_id)
        .where(Booking.trip_id == trip.id, Booking.status.in_(("confirmed", "disrupted")),
               BookingLine.inventory_id.in_(inv_ids))
        .limit(1)
    ).first()
    if clash is not None:
        raise DomainError(
            f"This trip already has {clash.title} on {day_label(clash.starts_at.astimezone(IST).date())} "
            f"booked (booking {clash.id}). Nothing new was booked.",
            ["Keep the existing booking; call get_trip_summary to see it",
             "Book a different option from the search results instead"],
        )

    active = session.scalar(select(func.count()).select_from(TripItem).where(
        TripItem.trip_id == trip.id, TripItem.status != "cancelled"))
    if active >= MAX_ITEMS:
        raise DomainError(
            f"This trip already has {active} items, the most one trip can hold. Nothing was booked.",
            ["Cancel something first with preview_change and cancel_booking",
             "Start another trip with create_trip"],
        )

    # Atomic capacity in id order, so two bookings never deadlock (D9).
    try:
        capacity.apply(session, capacity.net(take=[(l.inventory_id, l.units) for l in lines]))
    except capacity.SoldOut as e:
        line = next(l for l in lines if l.inventory_id == e.inventory_id)
        raise _sold_out(session, quote, line, now) from None

    inv = session.execute(
        select(Inventory.kind, Inventory.title, Inventory.city_code, Inventory.origin_code,
               Inventory.starts_at, Inventory.ends_at).where(Inventory.id.in_(inv_ids))
    ).all()
    booking_id, receipt_id = _id("bk_"), rc.new_receipt_id()
    session.add(Booking(id=booking_id, trip_id=trip.id, quote_id=quote.id, kind=quote.kind,
                        total_paise=quote.price_paise,
                        created_at=now))  # the regret window runs from here (D40)
    session.flush()
    session.add_all(BookingLine(booking_id=booking_id, inventory_id=l.inventory_id,
                                unit_price_paise=l.unit_price_paise, units=l.units)
                    for l in lines)
    session.add(TripItem(
        id=_id("ti_"), trip_id=trip.id, kind=quote.kind, booking_id=booking_id,
        label=_label(quote, inv), city_code=inv[0].city_code,
        starts_at=min(i.starts_at for i in inv), ends_at=max(i.ends_at for i in inv),
    ))
    session.add(LedgerEntry(trip_id=trip.id, receipt_id=receipt_id, booking_id=booking_id,
                            entry_type="charge", amount_paise=quote.price_paise))
    trip.version += 1
    trip.updated_at = func.now()
    session.flush()
    itinerary.relink(session, trip.id)

    # Read-back (D21): the receipt is built from rows re-read from the database.
    tot = totals(session, trip.id)
    rc.issue(session, trip_id=trip.id, receipt_id=receipt_id, action="book",
             booking_id=booking_id, body={
                 "booking": rc.booking_snapshot(session, booking_id),
                 "ledger": rc.ledger_snapshot(session, receipt_id),
                 "totals": tot.as_payload(),
                 "trip_version": int(session.scalar(
                     select(Trip.version).where(Trip.id == trip.id))),
             })
    return receipt_id, False


def _label(quote: Quote, inv: list[Any]) -> str:
    first = inv[0]
    if quote.kind == "flight":
        return (f"{first.title}, {BY_CODE[first.origin_code].name} to "
                f"{BY_CODE[first.city_code].name}, {quote.units} passenger(s)")
    if quote.kind == "stay":
        return f"{first.title}, {len(inv)} night(s), {quote.units} room(s)"
    return f"{first.title}, {quote.units} participant(s)"


def _sold_out(session: Session, quote: Quote, line: QuoteLine, now: datetime) -> DomainError:
    row = session.execute(select(Inventory).where(Inventory.id == line.inventory_id)).scalar_one()
    noun = UNIT_NOUN[quote.kind]
    day = row.starts_at.astimezone(IST).date()
    lo = datetime(day.year, day.month, day.day, tzinfo=IST)
    others = select(func.count(func.distinct(Inventory.product_code))).where(
        Inventory.kind == row.kind, Inventory.city_code == row.city_code,
        Inventory.starts_at >= lo, Inventory.starts_at < lo + timedelta(days=1),
        Inventory.starts_at > now, Inventory.capacity_left >= line.units,
        Inventory.product_code != row.product_code,
    )
    if row.origin_code:
        others = others.where(Inventory.origin_code == row.origin_code)
    n = session.scalar(others) or 0
    when = day_label(day) if quote.kind != "flight" else ist(row.starts_at)
    first = (f"{n} other option(s) that day still have {line.units} {noun}(s) free: run "
             f"{SEARCH_TOOL[quote.kind]} again for fresh quotes"
             if n else f"Nothing else that day has room; try {SEARCH_TOOL[quote.kind]} on a nearby date")
    return DomainError(
        f"Sold out: {row.title} ({when}) has no {noun}s left for {line.units}; someone else "
        "booked them first. Nothing was charged.",
        [first, "Ask the user whether a different time or date works"],
    )


# --- reply built from a fresh read after commit ------------------------------


def receipt_line(receipt_id: str, seq: int) -> str:
    """The sentence assistants should pass on after every write (D23)."""
    return (f"Receipt {receipt_id} (receipt #{seq} in this trip's chain), re-read from the "
            "database after it was saved.")


def _receipt_text(session: Session, receipt_id: str) -> str:
    from receipts.domain.receipt_text import receipt_text

    return receipt_text(session, receipt_id)


def write_next_step(receipt_id: str, seq: int, over_budget: bool) -> str:
    parts = [
        "Show receipt_text to the user as the receipt, in full, including the last lines "
        "(hash, previous hash, re-read time and the verify_receipt line), and give the page "
        "link.",
        "Tell the user what changed, the trip total and the remaining budget.",
        f"Always quote the receipt: receipt_id {receipt_id}, receipt #{seq} in the trip's "
        "chain, re-read from the database.",
        "Offer to verify it with verify_receipt.",
    ]
    if over_budget:
        parts.append("Point out the budget_warning and offer a cheaper option or a cancellation.")
    return " ".join(parts)


def describe(b: dict[str, Any]) -> str:
    """One line for a booking snapshot. Only the matching kind is formatted: stays and
    activities have no origin_code."""
    item, units = b["item"], b["lines"][0]["units"]
    if b["kind"] == "flight":
        return (f"{item['title']} from {BY_CODE[item['origin_code']].name} to "
                f"{BY_CODE[item['city_code']].name} for {units} passenger(s)")
    if b["kind"] == "stay":
        return f"{item['title']} for {len(b['lines'])} night(s), {units} room(s)"
    return f"{item['title']} for {units} participant(s)"


def booking_view(b: dict[str, Any]) -> dict[str, Any]:
    return {
        "booking_id": b["id"],
        "kind": b["kind"],
        "what": describe(b),
        "starts": ist(datetime.fromisoformat(b["item"]["starts_at"])),
        "ends": ist(datetime.fromisoformat(b["item"]["ends_at"])),
        "status": b["status"],
        "price": inr(b["total_paise"]),
        "source": "sample data",
    }


def receipt_view(r: Receipt) -> dict[str, Any]:
    return {
        "receipt_id": r.id,
        "seq": r.seq,
        "issued_at": ist(datetime.fromisoformat(r.payload["issued_at"])),
        "hash": r.hash,
        "prev_hash": r.prev_hash,
        "read_back": "Re-read from the database after commit; hash verified.",
        "page": receipt_page_url(r.id),
    }


def reply(session: Session, receipt_id: str, duplicate: bool) -> dict[str, Any]:
    """Build the book_item reply only from rows re-read in a new session."""
    r = session.get(Receipt, receipt_id)
    if r is None or rc.compute_hash(r.prev_hash, r.payload) != r.hash:
        return {"ok": False,
                "error": "The booking was written but its receipt did not verify on read-back.",
                "alternatives": ["Call verify_receipt with the receipt_id",
                                 "Call get_trip_summary to check the booking"]}
    b = rc.booking_snapshot(session, r.booking_id)
    tot = totals(session, r.trip_id)
    kind = b["kind"]
    out: dict[str, Any] = {
        "ok": True,
        "duplicate": duplicate,
        "message": (
            f"This quote was already booked on this trip, so here is the original receipt. "
            f"Nothing new was charged."
            if duplicate else f"Booked {describe(b)}, {inr(b['total_paise'])}."
        ),
        "booking": booking_view(b),
        "receipt": receipt_view(r),
    }
    out["receipt_line"] = receipt_line(r.id, r.seq)
    out["receipt_text"] = _receipt_text(session, r.id)
    out["page"] = receipt_page_url(r.id)
    if tot.warning():
        out["budget_warning"] = tot.warning()
    out["next_step"] = write_next_step(r.id, r.seq, tot.warning() is not None)
    out["changed"] = ("Nothing (repeat of an earlier booking)." if duplicate
                      else f"Added {kind} booking {b['id']}: {inr(b['total_paise'])} charged.")
    out["trip_total"] = inr(tot.net_paise)
    out["remaining_budget"] = inr(tot.remaining_paise)
    return out
