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

from receipts.domain import capacity, itinerary, regret
from receipts.domain import quotes as quote_mod
from receipts.domain import receipts as rc
from receipts.domain import trips
from receipts.domain.cities import BY_CODE
from receipts.domain.formatting import day_label, inr, ist, item_times
from receipts.domain.ledger import totals
from receipts.domain.policy import REGRET_WINDOW, refund_for
from receipts.errors import DomainError
from receipts.config import IST, receipt_page_url
from receipts.models import (
    Booking, BookingLine, Inventory, LedgerEntry, Preview, Quote, QuoteLine, Receipt, Trip,
    TripItem,
)

MAX_ITEMS = 50  # D6
CONFIRM_TTL = timedelta(minutes=15)  # D40
UNIT_NOUN = {"flight": "seat", "stay": "room", "activity": "spot", "train": "seat",
             "bus": "seat", "cab": "car"}
SEARCH_TOOL = {"flight": "search_flights", "stay": "search_stays", "activity": "search_activities",
               "train": "search_trains", "bus": "search_buses", "cab": "search_cabs"}


def _id(prefix: str) -> str:
    return prefix + secrets.token_urlsafe(9)


def _busy() -> DomainError:
    return DomainError(
        "The server is busy finishing another change to this trip. Nothing was booked.",
        ["Wait a moment and call book_item again with the same quote_id and confirmation_id "
         "(it is safe to retry: it never books twice)",
         "Call get_trip_summary to see the trip as it is now"],
    )


def busy_approving(tool: str) -> DomainError:
    return DomainError(
        "The server is busy finishing another change to this trip. Nothing was changed.",
        [f"Wait a moment and call {tool} again with the same preview_id (it is safe to retry: "
         "it never applies twice)",
         "Call get_trip_summary to see the trip as it is now"],
    )


def book(session: Session, *, trip_id: str, quote_id: str, confirmation_id: str | None,
         now: datetime) -> tuple[str, bool]:
    """Book a quote into a trip with a confirmation from request_confirmation (D40).
    Returns (receipt_id, duplicate)."""
    try:
        with session.begin_nested():
            session.execute(text("SET LOCAL lock_timeout = '2s'"))
            return _book(session, trip_id=trip_id, quote_id=(quote_id or "").strip(),
                         confirmation_id=(confirmation_id or "").strip(), now=now)
    except OperationalError as e:
        if getattr(e.orig, "sqlstate", None) in ("55P03", "57014"):  # lock / statement timeout
            raise _busy() from None
        raise


def _existing(session: Session, trip_id: str, quote_id: str) -> str | None:
    """Idempotency first (D21): a retry gets the original receipt even if the quote expired."""
    existing = session.scalar(
        select(Booking).where(Booking.trip_id == trip_id, Booking.quote_id == quote_id)
    )
    if existing is None:
        return None
    # The receipt that created it: a book, or the change that brought this quote in.
    return session.scalar(select(Receipt.id).where(Receipt.booking_id == existing.id)
                          .order_by(Receipt.seq).limit(1))


def _checks(session: Session, trip: Trip, quote_id: str,
            now: datetime) -> tuple[Quote, list[QuoteLine], list[str]]:
    """Everything that must hold before booking, shared by both steps."""
    if trip.status != "active":
        raise DomainError(f"Trip {trip.id} is closed, so nothing new can be booked on it.",
                          ["Call create_trip to start a new trip",
                           "Call get_trip_summary to see what this trip holds"])

    quote = quote_mod.get_valid_quote(session, quote_id, now)
    lines = session.scalars(
        select(QuoteLine).where(QuoteLine.quote_id == quote.id).order_by(QuoteLine.inventory_id)
    ).all()
    inv_ids = [l.inventory_id for l in lines]
    first = session.execute(select(Inventory.title, Inventory.starts_at)
                            .where(Inventory.id.in_(inv_ids))
                            .order_by(Inventory.starts_at).limit(1)).one()
    if first.starts_at <= now:
        raise started_error(first.title, first.starts_at, quote.kind, "booked")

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
    return quote, list(lines), inv_ids


def started_error(title: str, starts_at: datetime, kind: str, verb: str) -> DomainError:
    return DomainError(
        f"{title} has already started (at {ist(starts_at)}), so it can't be {verb}. Nothing "
        "was booked or changed.",
        [f"Run {SEARCH_TOOL[kind]} again: it only lists options that haven't started",
         "Ask the user whether a later time or date works"])


def _inv(session: Session, inv_ids: list[str]) -> list[Any]:
    return session.execute(
        select(Inventory.kind, Inventory.title, Inventory.city_code, Inventory.origin_code,
               Inventory.starts_at, Inventory.ends_at, Inventory.capacity_left, Inventory.id)
        .where(Inventory.id.in_(inv_ids))
    ).all()


def _refresh(quote_id: str) -> list[str]:
    return [f"Call book_item(trip_id, quote_id='{quote_id}') again without a confirmation_id "
            "for fresh details and terms, and ask the user again",
            "If the quote has expired, search again for a fresh quote"]


def _confirmation(session: Session, trip: Trip, quote_id: str, cid: str) -> Preview:
    if not cid:
        raise DomainError("book_item needs the user's confirmation first. Nothing was booked.",
                          _refresh(quote_id))
    c = session.scalar(select(Preview).where(Preview.id == cid)
                       .with_for_update().execution_options(populate_existing=True))
    if c is None or c.trip_id != trip.id or c.action != "book":
        raise DomainError(f"I can't find confirmation '{cid}' for trip {trip.id}. Nothing was "
                          "booked.", _refresh(quote_id))
    if c.payload["quote_id"] != quote_id:
        raise DomainError(f"Confirmation {cid} is for quote {c.payload['quote_id']}, not "
                          f"{quote_id}. Nothing was booked.", _refresh(quote_id))
    return c


def material(terms: dict[str, Any]) -> dict[str, Any]:
    """What the user agreed to (D40): the refund if cancelled now, its basis, whether the
    regret window is offered, and whether it starts within 48 hours. Times that only move
    with the clock, such as "free until 15:55", are not part of it."""
    return {
        "refund_if_cancelled_now": terms["refund_if_cancelled_now"],
        "basis": terms["basis"],
        "regret_window_offered": not terms["regret_window"].startswith("Not offered"),
        "starts_within_48_hours": terms["starts_within_48_hours"],
    }


def _check_confirmation(c: Preview, quote: Quote, terms: dict[str, Any], quote_id: str,
                        now: datetime) -> None:
    """A confirmation is bound to its trip, its quote and the price and terms shown. It is
    not bound to the trip version: several can be open at once (D40)."""
    if c.expires_at < now:  # usable up to and including its expiry time (B12)
        raise DomainError(f"Confirmation {c.id} expired at {ist(c.expires_at)}. Nothing was "
                          "booked.", _refresh(quote_id))
    shown_price = int(c.payload.get("price_paise", c.net_paise))
    if int(quote.price_paise) != shown_price:
        raise DomainError(
            f"The price changed since it was shown: {inr(shown_price)} then, "
            f"{inr(quote.price_paise)} now. Nothing was booked.", _refresh(quote_id))
    before, after = material(c.payload["terms"]), material(terms)
    if before != after:
        what = "; ".join(f"{k.replace('_', ' ')}: {before[k]} then, {after[k]} now"
                         for k in after if before.get(k) != after[k])
        raise DomainError(
            f"The cancellation terms changed since they were shown ({what}). Nothing was "
            "booked.", _refresh(quote_id))


def _book(session: Session, *, trip_id: str, quote_id: str, confirmation_id: str,
          now: datetime) -> tuple[str, bool]:
    trip = trips.lock(session, trip_id)
    dup = _existing(session, trip.id, quote_id)
    if dup is not None:
        return dup, True
    q0 = session.get(Quote, (quote_id or "").strip())
    if q0 is not None and q0.expires_at < now:  # step 2 never books an expired quote (D53)
        quote_mod.get_valid_quote(session, q0.id, now)
    c = _confirmation(session, trip, quote_id, confirmation_id)
    if c.consumed_at is not None:
        return c.result_receipt_id, True
    quote, lines, inv_ids = _checks(session, trip, quote_id, now)
    starts = min(i.starts_at for i in _inv(session, inv_ids))
    terms = regret.new_booking_terms(session, trip.id, inv_ids, int(quote.price_paise),
                                     starts, now)
    _check_confirmation(c, quote, terms, quote_id, now)

    # Atomic capacity in id order, so two bookings never deadlock (D9).
    try:
        capacity.apply(session, capacity.net(take=[(l.inventory_id, l.units) for l in lines]))
    except capacity.SoldOut as e:
        line = next(l for l in lines if l.inventory_id == e.inventory_id)
        raise _sold_out(session, quote, line, now) from None

    inv = _inv(session, inv_ids)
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
                 "cancellation": terms,  # D40: the terms as booked, hashed
                 "confirmation": {
                     "confirmation_id": c.id,
                     "confirmed": True,
                     "terms_shown_at": c.payload["shown_at"],
                     "confirmed_at": rc.iso(now),
                     "terms_shown": c.payload["terms"],
                     "trip_total_after_shown_paise": c.payload.get("trip_total_after_paise"),
                     "what_this_proves": PROOF,
                 },
             })
    c.consumed_at = now
    c.result_receipt_id = receipt_id
    session.flush()
    return receipt_id, False


PEOPLE = {"flight": ("passengers", "passenger(s)"), "stay": ("guests", "guest(s)"),
          "activity": ("participants", "participant(s)"),
          "train": ("passengers", "passenger(s)"), "bus": ("passengers", "passenger(s)"),
          "cab": ("passengers", "traveller(s)")}


def traveller_mismatch(trip: Trip, quote: Quote) -> str | None:
    """B9: a quote searched for a different number of people than the trip has. A warning,
    not a block: the user may be booking for part of the group."""
    travellers = (trip.preferences or {}).get("travellers")
    arg, noun = PEOPLE[quote.kind]
    people = (quote.params or {}).get(arg)
    if not travellers or not people or int(people) == int(travellers):
        return None
    return (f"This option is for {people} {noun}, but the trip is for {travellers} "
            f"traveller(s). Ask the user which is right before they say yes; if it should be "
            f"{travellers}, run {SEARCH_TOOL[quote.kind]} again with {arg}={travellers}.")


PROOF = ("The server returned these details and terms with this confirmation_id before "
         "booking, and book_item was then called with it. This proves the terms were returned "
         "before booking, not that the user said yes.")


# --- step 1: details, terms and a confirmation_id; books nothing (D40) ---------------


def request_confirmation(session: Session, *, trip_id: str, quote_id: str,
                         now: datetime) -> dict[str, Any]:
    """Returns {"duplicate_receipt_id": ...} for an already-booked quote, else the
    awaiting_confirmation reply. Writes only the confirmation row."""
    quote_id = (quote_id or "").strip()
    trip = trips.get(session, trip_id)
    dup = _existing(session, trip.id, quote_id)
    if dup is not None:
        return {"duplicate_receipt_id": dup}
    refreshed: dict[str, Any] | None = None
    old = session.get(Quote, quote_id)
    if old is not None and old.expires_at < now:  # D53: re-quote the same rows, ask again
        new = quote_mod.refresh(session, old, now)
        refreshed = {"old_quote_id": old.id, "new_quote_id": new.id,
                     "old_price": inr(old.price_paise), "new_price": inr(new.price_paise),
                     "price_changed": int(new.price_paise) != int(old.price_paise)}
        quote_id = new.id
    quote, lines, inv_ids = _checks(session, trip, quote_id, now)
    inv = _inv(session, inv_ids)
    left = {i.id: i.capacity_left for i in inv}
    for l in lines:
        if left[l.inventory_id] < l.units:
            raise _sold_out(session, quote, l, now)
    starts, ends = min(i.starts_at for i in inv), max(i.ends_at for i in inv)
    price = int(quote.price_paise)
    terms = regret.new_booking_terms(session, trip.id, inv_ids, price, starts, now)
    before = totals(session, trip.id)
    after_net = before.net_paise + price
    remaining_after = before.budget_paise - after_net
    starts_text, ends_text = item_times(starts, ends, quote.kind, inv[0].city_code,
                                        inv[0].origin_code)
    details = {
        "kind": quote.kind,
        "what": _label(quote, inv),
        "starts": starts_text,
        "ends": ends_text,
        "price": inr(price),
        "source": "sample data",
    }
    if inv[0].origin_code:  # flights, trains, buses, intercity cabs (D58)
        details["from_to"] = (f"{BY_CODE[inv[0].origin_code].name} to "
                              f"{BY_CODE[inv[0].city_code].name}")
    else:
        details["city"] = BY_CODE[inv[0].city_code].name
    cid = _id("cf_")
    expires = min(now + CONFIRM_TTL, quote.expires_at)
    session.add(Preview(id=cid, trip_id=trip.id, trip_version=trip.version, action="book",
                        target_booking_id=None, net_paise=price, expires_at=expires,
                        payload={"quote_id": quote.id, "details": details, "terms": terms,
                                 "price_paise": price,
                                 "trip_total_after_paise": after_net,
                                 "last_seq": int(session.scalar(
                                     select(func.max(Receipt.seq))
                                     .where(Receipt.trip_id == trip.id)) or 0),
                                 "shown_at": rc.iso(now)}))
    session.flush()
    out: dict[str, Any] = {
        "ok": True,
        "status": "awaiting_confirmation",
        "needs_confirmation": True,
        "booked": False,
        "quote_id": quote.id,
        "message": (f"Nothing is booked yet. Ready to book {details['what']}, "
                    f"{details['starts']}, for {inr(price)}, once the user says yes."),
        "details": details,
        "cancellation": terms,
        "trip_total_after": inr(after_net),
        "remaining_budget_after": inr(remaining_after),
        "confirmation_id": cid,
        "confirmation_expires_at": ist(expires),
    }
    if remaining_after < 0:
        out["budget_warning"] = (f"Booking this takes the trip {inr(-remaining_after)} over "
                                 "budget. Tell the user before they say yes.")
    mismatch = traveller_mismatch(trip, quote)
    if mismatch:
        out["traveller_warning"] = mismatch
    if refreshed:
        out["quote_refreshed"] = refreshed
        out["refresh_note"] = (
            f"The earlier quote had expired, so this is a fresh quote ({quote.id}) for the "
            "same option. " + (f"The price changed from {refreshed['old_price']} to "
                               f"{refreshed['new_price']}. " if refreshed["price_changed"]
                               else "The price is unchanged. ")
            + "Ask the user to confirm again with these details and terms.")
    warn = soon_warning(terms, price, starts, now)
    if warn:
        out["warning"] = warn
    out["next_step"] = (
        ("Say the warning to the user first, in plain words, before asking for a yes. "
         if warn else "") +
        "Show the user these details (what, when, price, and anything that differs from what "
        "they asked) and the cancellation terms (free_cancellation_until, "
        "refund_if_cancelled_now, regret_window), and any traveller_warning or "
        "budget_warning, and ask for a clear yes. Only after they say "
        f"yes, call book_item(trip_id, quote_id='{quote.id}', confirmation_id='{cid}') before "
        f"{ist(expires)}. If they say no, do nothing; it expires by itself. Several "
        "confirmations can be open at once (for example a flight and a hotel the user agreed "
        "to together); each stays valid unless its quote expires, its price or terms change, "
        "or the item sells out.")
    out["changed"] = "Nothing: waiting for the user's yes."
    out["trip_total"] = inr(before.net_paise)
    out["remaining_budget"] = inr(before.remaining_paise)
    return out


def soon_warning(terms: dict[str, Any], price_paise: int, starts: datetime,
                 now: datetime) -> str | None:
    """Step 1 only: a plain sentence when it starts within 48 hours, so the user hears that
    the free-cancellation period is short before they say yes. The figure comes from the
    refund policy (refund_for), never a fixed percentage."""
    if not terms["starts_within_48_hours"]:
        return None
    if not terms["basis"].startswith("regret window"):
        r = refund_for(price_paise, starts, now)
        return ("This starts within 48 hours and the 60-minute regret window isn't available "
                f"for it on this trip, so cancelling now refunds only {inr(r.paise)} "
                f"({r.percent}%), and nothing once it has started.")
    if starts - now <= REGRET_WINDOW:
        return (f"This starts within the hour, at {ist(starts)}: cancelling refunds in full "
                "until then, and nothing once it has started.")
    r = refund_for(price_paise, starts, now + REGRET_WINDOW)
    return ("This starts within 48 hours: after the first 60 minutes, cancelling refunds only "
            f"{inr(r.paise)} ({r.percent}%), and nothing once it has started.")


def _label(quote: Quote, inv: list[Any]) -> str:
    first = inv[0]
    if quote.kind == "cab":  # D58: per car; the title names the vehicle and the route
        return f"{first.title}, {quote.units} car(s)"
    if quote.kind in ("flight", "train", "bus"):  # D58: the title has train number and class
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
    if b["kind"] == "cab":  # D58: the title already says the vehicle, route or city
        return f"{item['title']} for {units} car(s)"
    if b["kind"] in ("flight", "train", "bus"):
        return (f"{item['title']} from {BY_CODE[item['origin_code']].name} to "
                f"{BY_CODE[item['city_code']].name} for {units} passenger(s)")
    if b["kind"] == "stay":
        return f"{item['title']} for {len(b['lines'])} night(s), {units} {_stay_unit(item['title'])}"
    if "(per car," in item["title"]:  # D54: private transfers are priced per car
        return f"{item['title']} for {units} car(s)"
    return f"{item['title']} for {units} participant(s)"


def _stay_unit(title: str) -> str:
    """D53: a villa or a dorm bed is not a 'room'. The snapshot keeps only the title."""
    for word, unit in ((" Villas ", "villa(s)"), (" Apartments ", "apartment(s)"),
                       (" Hostel ", "bed(s)")):
        if word in f" {title} ":
            return unit
    return "room(s)"


def booking_view(b: dict[str, Any]) -> dict[str, Any]:
    item = b["item"]
    starts, ends = item_times(datetime.fromisoformat(item["starts_at"]),
                              datetime.fromisoformat(item["ends_at"]), b["kind"],
                              item.get("city_code"), item.get("origin_code"))
    return {
        "booking_id": b["id"],
        "kind": b["kind"],
        "what": describe(b),
        "starts": starts,
        "ends": ends,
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
    body = r.payload or {}
    if body.get("cancellation"):
        out["cancellation"] = body["cancellation"]
    if body.get("confirmation"):
        conf = body["confirmation"]
        out["confirmation"] = {
            "confirmed": True,
            "confirmation_id": conf["confirmation_id"],
            "terms_shown_at": ist(datetime.fromisoformat(conf["terms_shown_at"])),
            "confirmed_at": ist(datetime.fromisoformat(conf["confirmed_at"])),
            "what_this_proves": conf["what_this_proves"],
        }
        shown = conf.get("trip_total_after_shown_paise")
        now_total = (body.get("totals") or {}).get("net_paise")
        if shown is not None and now_total is not None and shown != now_total:
            # B: only warn when something other than the user's own confirmed bookings moved
            # the total (a change, cancellation, reset or disruption). Booking a flight and a
            # hotel one after the other is expected and needs no warning (D53).
            pv = session.get(Preview, conf["confirmation_id"])
            last_seq = (pv.payload or {}).get("last_seq") if pv is not None else None
            others = {"unknown"} if last_seq is None else set(session.scalars(
                select(Receipt.action).where(Receipt.trip_id == r.trip_id,
                                             Receipt.seq > last_seq, Receipt.seq < r.seq)))
            if others - {"book"}:
                out["since_confirmation"] = (
                    f"The trip changed after these details were shown (a change or "
                    f"cancellation), so the trip total is now {inr(now_total)}, not the "
                    f"{inr(shown)} shown. Tell the user.")
            else:
                out["trip_total_note"] = (
                    f"Trip total {inr(now_total)} includes the other bookings confirmed since "
                    "these details were shown.")
    out["receipt_line"] = receipt_line(r.id, r.seq)
    out["receipt_text"] = _receipt_text(session, r.id)
    out["page"] = receipt_page_url(r.id)
    if tot.warning():
        out["budget_warning"] = tot.warning()
    out["next_step"] = write_next_step(r.id, r.seq, tot.warning() is not None)
    if "cancellation" in out:
        out["next_step"] = ("Tell the user the cancellation terms (free_cancellation_until and "
                            "the regret window). " + out["next_step"])
    out["changed"] = ("Nothing (repeat of an earlier booking)." if duplicate
                      else f"Added {kind} booking {b['id']}: {inr(b['total_paise'])} charged.")
    out["trip_total"] = inr(tot.net_paise)
    out["remaining_budget"] = inr(tot.remaining_paise)
    return out
