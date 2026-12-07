"""Whole-trip booking and cancellation (D55), built from the single-item paths.

book_trip:   step 1 makes one ordinary confirmation per quote (book_item step 1, quote
             refresh included) and shows ONE combined preview and total. Step 2 books every
             item in ONE transaction through booking.book: all or nothing. Each booking keeps
             its own receipt in the trip's hash chain, so the ledger and receipt checks are
             exactly those of single bookings. Retrying is safe: booked quotes come back as
             duplicates and nothing is charged twice.
cancel_trip: step 1 previews a cancellation for every active booking (changes.preview) and
             shows the exact total refund. Step 2 cancels them all in ONE transaction. Each is
             previewed again at that moment and approved through changes.approve; if any
             refund differs from what the customer was shown, nothing is cancelled.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from receipts.domain import booking, changes, trips
from receipts.domain.formatting import inr, ist
from receipts.domain.ledger import totals
from receipts.errors import DomainError
from receipts.models import Booking, Preview, Quote

MAX_ITEMS = 8


def _ids(raw: list[str] | None, what: str) -> list[str]:
    ids = [i.strip() for i in (raw or []) if isinstance(i, str) and i.strip()]
    if not 1 <= len(ids) <= MAX_ITEMS:
        raise DomainError(f"Give 1 to {MAX_ITEMS} {what}; got {len(ids)}.",
                          [f"Pass the {what} as a list, e.g. from plan_trip's package"])
    if len(set(ids)) != len(ids):
        raise DomainError(f"A {what[:-1]} is listed twice.", ["List each one once"])
    return ids


# --- book_trip ---------------------------------------------------------------------------


def preview_booking(session: Session, *, trip_id: str, quote_ids: list[str],
                    now: datetime) -> dict[str, Any]:
    qids = _ids(quote_ids, "quote_ids")
    trip = trips.get(session, trip_id)
    before = totals(session, trip.id)
    items, already, warnings = [], [], []
    total = 0
    for qid in qids:
        step = booking.request_confirmation(session, trip_id=trip.id, quote_id=qid, now=now)
        if "duplicate_receipt_id" in step:
            already.append({"quote_id": qid, "receipt_id": step["duplicate_receipt_id"]})
            continue
        price = int(session.get(Quote, step["quote_id"]).price_paise)
        total += price
        d = step["details"]
        items.append({
            "quote_id": step["quote_id"], "confirmation_id": step["confirmation_id"],
            "kind": d["kind"], "what": d["what"], "starts": d["starts"], "ends": d["ends"],
            "price": d["price"],
            "free_cancellation_until": step["cancellation"].get("free_cancellation_until"),
            "confirmation_expires_at": step["confirmation_expires_at"],
            **({"quote_refreshed": step["quote_refreshed"]} if step.get("quote_refreshed")
               else {}),
        })
        for k in ("warning", "traveller_warning", "refresh_note"):
            if step.get(k):
                warnings.append(f"{d['what']}: {step[k]}")
    after = before.net_paise + total
    left = before.budget_paise - after
    out: dict[str, Any] = {
        "ok": True, "status": "awaiting_confirmation", "booked": False,
        "message": (f"Nothing is booked yet. Ready to book {len(items)} item(s) for "
                    f"{inr(total)} in one go, once the user says yes."),
        "items": items,
        "total": inr(total),
        "trip_total_after": inr(after),
        "remaining_budget_after": inr(left),
        "quote_ids": [i["quote_id"] for i in items],
        "confirmation_ids": [i["confirmation_id"] for i in items],
        "expires_at": min((i["confirmation_expires_at"] for i in items), default=None),
    }
    if already:
        out["already_booked"] = already
    if left < 0:
        out["budget_warning"] = (f"Booking all of these takes the trip {inr(-left)} over "
                                 "budget. Tell the user before they say yes.")
    if warnings:
        out["warnings"] = warnings
    out["next_step"] = (
        "Show the combined preview (each item, the total, the budget after, the cancellation "
        "deadlines and any warning) and ask ONE clear yes for all of it. Only then call "
        "book_trip(trip_id, quote_ids, confirmation_ids) with the lists exactly as given. "
        "Nothing is booked unless every item books.")
    return out


def book_all(session: Session, *, trip_id: str, quote_ids: list[str],
             confirmation_ids: list[str], now: datetime) -> list[tuple[str, bool]]:
    """Book every quote in the caller's ONE transaction. Any failure raises and the caller's
    transaction rolls back every item."""
    qids = _ids(quote_ids, "quote_ids")
    cids = [c.strip() for c in (confirmation_ids or []) if isinstance(c, str)]
    if len(cids) != len(qids):
        raise DomainError(
            f"Give one confirmation_id per quote_id ({len(qids)} quote(s), {len(cids)} "
            "confirmation(s)). Nothing was booked.",
            ["Call book_trip without confirmation_ids to get them, then ask the user again"])
    out = []
    for i, (qid, cid) in enumerate(zip(qids, cids), start=1):
        try:
            out.append(booking.book(session, trip_id=trip_id, quote_id=qid,
                                    confirmation_id=cid, now=now))
        except DomainError as e:
            raise DomainError(
                f"Item {i} of {len(qids)} could not be booked: {e.message} Nothing on the "
                "trip was booked.", e.alternatives) from None
    return out


# --- cancel_trip -------------------------------------------------------------------------


def _active(session: Session, trip_id: str) -> list[Booking]:
    return list(session.scalars(
        select(Booking).where(Booking.trip_id == trip_id,
                              Booking.status.in_(("confirmed", "disrupted")))
        .order_by(Booking.created_at, Booking.id)))


def _simulate(session: Session, trip_id: str, booking_ids: list[str],
              now: datetime) -> dict[str, tuple[int, str]]:
    """The exact refund of each booking when they are cancelled one after another, in this
    order: run the real cancellations inside a savepoint, read the refunds, roll back.
    Needed because cancelling one can change another's refund (for example the per-trip
    regret-window limit). Nothing persists."""
    sp = session.begin_nested()
    out: dict[str, tuple[int, str]] = {}
    try:
        for bid in booking_ids:
            p = changes.preview(session, trip_id=trip_id, booking_id=bid, action="cancel",
                                new_quote_id=None, now=now)
            out[bid] = (int(session.get(Preview, p["preview_id"]).payload["refund_paise"]),
                        p["refund_reason"])
            changes.approve(session, trip_id=trip_id, preview_id=p["preview_id"],
                            action="cancel", now=now)
    finally:
        sp.rollback()
    return out


def preview_cancel(session: Session, *, trip_id: str, now: datetime) -> dict[str, Any]:
    trip = trips.get(session, trip_id)
    active_ids = [b.id for b in _active(session, trip.id)]
    if not active_ids:
        raise DomainError("This trip has no active bookings, so there is nothing to cancel.",
                          ["Call get_trip_summary to see the trip"])
    sim = _simulate(session, trip.id, active_ids, now)
    before = totals(session, trip.id)
    items, refund = [], 0
    for bid in active_ids:
        p = changes.preview(session, trip_id=trip.id, booking_id=bid, action="cancel",
                            new_quote_id=None, now=now)
        row = session.get(Preview, p["preview_id"])
        paise, reason = sim[bid]
        # What the customer is shown, and what step 2 must match exactly (D55).
        row.payload = {**row.payload, "bundle_refund_paise": paise}
        refund += paise
        items.append({"preview_id": p["preview_id"], "booking_id": bid,
                      "what": p["current_booking"]["what"],
                      "starts": p["current_booking"]["starts"],
                      "paid": p["current_booking"]["price"], "refund": inr(paise),
                      "refund_reason": reason,
                      "expires_at": p["preview_expires_at"]})
    session.flush()
    after = before.net_paise - refund
    return {
        "ok": True, "status": "preview", "cancelled": False,
        "message": (f"Preview only: cancelling all {len(items)} booking(s) refunds "
                    f"{inr(refund)}. Nothing is cancelled yet."),
        "items": items,
        "total_refund": inr(refund),
        "trip_total_after": inr(after),
        "remaining_budget_after": inr(before.budget_paise - after),
        "preview_ids": [i["preview_id"] for i in items],
        "expires_at": min(i["expires_at"] for i in items),
        "next_step": ("Show each booking's refund and the total refund, and ask ONE clear yes. "
                      "Only then call cancel_trip(trip_id, preview_ids) with the list exactly "
                      "as given. If any refund has changed by then, nothing is cancelled."),
    }


def cancel_all(session: Session, *, trip_id: str, preview_ids: list[str],
               now: datetime) -> list[tuple[str, bool]]:
    pids = _ids(preview_ids, "preview_ids")
    trip = trips.lock(session, trip_id)
    out: list[tuple[str, bool]] = []
    for pid in pids:
        p = session.scalar(select(Preview).where(Preview.id == pid).with_for_update())
        if p is None or p.trip_id != trip.id or p.action != "cancel":
            raise DomainError(f"I can't find cancellation preview '{pid}' for this trip. "
                              "Nothing was cancelled.",
                              ["Call cancel_trip(trip_id) without preview_ids for a new preview"])
        if p.consumed_at is not None:  # a retry: already cancelled
            out.append((p.result_receipt_id, True))
            continue
        if p.expires_at < now:
            raise DomainError(f"The cancellation preview expired at {ist(p.expires_at)}. "
                              "Nothing was cancelled.",
                              ["Call cancel_trip(trip_id) again for current refunds"])
        shown = int(p.payload.get("bundle_refund_paise", p.payload["refund_paise"]))
        fresh = changes.preview(session, trip_id=trip.id, booking_id=p.target_booking_id,
                                action="cancel", new_quote_id=None, now=now)
        now_refund = int(session.get(Preview, fresh["preview_id"]).payload["refund_paise"])
        if now_refund != shown:
            raise DomainError(
                f"The refund for {fresh['current_booking']['what']} is now {inr(now_refund)}, "
                f"not the {inr(shown)} shown. Nothing was cancelled.",
                ["Call cancel_trip(trip_id) again and show the user the new refunds"])
        rid, dup = changes.approve(session, trip_id=trip.id, preview_id=fresh["preview_id"],
                                   action="cancel", now=now)
        p.consumed_at, p.result_receipt_id = now, rid
        out.append((rid, dup))
    session.flush()
    return out
