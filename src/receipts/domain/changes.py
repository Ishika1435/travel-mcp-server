"""Preview-then-approve for changes and cancellations (D23, D24, D25).

preview() writes only a previews row holding the trip version, the amounts and the
policy line. approve() applies exactly what was previewed, once: a used preview returns
its original receipt, a preview from an older trip version is rejected as stale.
"""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from receipts.domain import capacity, disruptions, itinerary, trips
from receipts.domain import quotes as quote_mod
from receipts.domain import receipts as rc
from receipts.domain.booking import (
    busy_approving, _id, _label, _receipt_text, _sold_out, booking_view, describe, receipt_line,
    receipt_view, started_error, write_next_step,
)
from receipts.domain.formatting import check_choice, inr, ist
from receipts.domain.ledger import totals
from receipts.domain.policy import POLICY_TEXT, REGRET_TEXT, REGRET_WINDOW, refund_for
from receipts.errors import DomainError
from receipts.models import (
    Booking, BookingLine, Inventory, LedgerEntry, Preview, Quote, QuoteLine, Receipt, Trip,
    TripItem,
)

PREVIEW_TTL = timedelta(minutes=15)


def _booking_of_trip(session: Session, trip_id: str, booking_id: str) -> Booking:
    b = session.get(Booking, (booking_id or "").strip())
    if b is None or b.trip_id != trip_id:
        raise DomainError(
            f"Trip {trip_id} has no booking '{booking_id}'. Booking ids look like bk_ followed "
            "by 12 characters.",
            ["Call get_trip_summary to list this trip's bookings and their booking_id",
             "Check the booking_id was copied exactly"],
        )
    if b.status not in ("confirmed", "disrupted"):  # a disrupted booking is repaired here (D31)
        raise DomainError(
            f"Booking {b.id} is already {b.status}, so it can't be changed or cancelled.",
            ["Call get_trip_summary to see the trip's current bookings",
             "Book something new with book_item"],
        )
    return b


def _item_of(session: Session, booking_id: str) -> TripItem:
    return session.scalar(select(TripItem).where(TripItem.booking_id == booking_id))


def _net_text(net: int) -> str:
    if net > 0:
        return f"The user pays {inr(net)} more."
    if net < 0:
        return f"The user gets {inr(-net)} back."
    return "No money changes hands."


# --- preview -----------------------------------------------------------------------


def preview(session: Session, *, trip_id: str, booking_id: str, action: str,
            new_quote_id: str | None, now: datetime) -> dict[str, Any]:
    act = check_choice(action, "action", ("change", "cancel"))
    trip = trips.get(session, trip_id)
    b = _booking_of_trip(session, trip.id, booking_id)
    item = _item_of(session, b.id)
    old = rc.booking_snapshot(session, b.id)
    refund, basis = disruptions.refund_basis(session, trip.id, b, item, now)  # D33
    expires = now + PREVIEW_TTL
    if basis["type"] == "regret_window":  # D40: the full refund holds only until the window ends
        expires = min(expires, b.created_at + REGRET_WINDOW)
    new_info: dict[str, Any] | None = None
    charge = 0

    if act == "change":
        if not new_quote_id:
            raise DomainError(
                "To change a booking I need new_quote_id: the quote for what it should become.",
                [f"Run {'search_' + ('flights' if b.kind == 'flight' else b.kind + 's')} for the "
                 "new option, then call preview_change again with its quote_id",
                 "Use action='cancel' to cancel it instead"],
            )
        q = quote_mod.get_valid_quote(session, new_quote_id, now)
        if q.kind != b.kind:
            raise DomainError(
                f"Booking {b.id} is a {b.kind}, but quote {q.id} is for a {q.kind}. A change must "
                "keep the same kind.",
                [f"Search for a different {b.kind} and preview with that quote_id",
                 f"Book the {q.kind} separately with book_item"],
            )
        if q.id == b.quote_id:
            raise DomainError("That is the quote this booking already uses, so nothing would change.",
                              ["Search again for the option the user wants instead",
                               "Leave the booking as it is"])
        new_lines = session.scalars(select(QuoteLine).where(QuoteLine.quote_id == q.id)
                                    .order_by(QuoteLine.inventory_id)).all()
        cancelled_rows = disruptions.is_cancelled_inventory(session, trip.id, b.id)
        if cancelled_rows & {l.inventory_id for l in new_lines}:
            raise DomainError(
                f"That is the same {b.kind} the provider cancelled for booking {b.id}, so it "
                "can't be the repair.",
                ["Call find_repairs(trip_id) for real replacement options",
                 "Use action='cancel' for a refund instead"])
        clash = session.scalar(
            select(Booking.id).join(BookingLine, BookingLine.booking_id == Booking.id)
            .where(Booking.trip_id == trip.id, Booking.status.in_(("confirmed", "disrupted")),
                   Booking.id != b.id,
                   BookingLine.inventory_id.in_([l.inventory_id for l in new_lines])).limit(1))
        if clash:
            raise DomainError(f"The trip already holds that option in booking {clash}.",
                              ["Pick a different option from the search results",
                               "Call get_trip_summary to see the existing booking"])
        inv = session.execute(select(Inventory.title, Inventory.starts_at, Inventory.ends_at)
                              .where(Inventory.id.in_([l.inventory_id for l in new_lines]))).all()
        first = min(inv, key=lambda i: i.starts_at)
        if first.starts_at <= now:  # B9
            raise started_error(first.title, first.starts_at, q.kind, "the new booking")
        charge = int(q.price_paise)
        new_info = {
            "quote_id": q.id,
            "title": inv[0].title,
            "starts": ist(min(i.starts_at for i in inv)),
            "ends": ist(max(i.ends_at for i in inv)),
            "units": int(q.units),
            "price_paise": charge,
            "lines": [{"inventory_id": l.inventory_id, "units": int(l.units)} for l in new_lines],
        }
        expires = min(expires, q.expires_at)

    net = charge - refund.paise
    deps = [{"item_id": d.id, "what": d.label} for d in itinerary.descendants(session, item.id)]
    before = totals(session, trip.id)
    after_net = before.net_paise + net
    payload = {
        "action": act,
        "booking": old,
        "new": new_info,
        "refund_paise": refund.paise,
        "refund_percent": refund.percent,
        "refund_reason": refund.reason,
        "refund_basis": basis,
        "charge_paise": charge,
        "net_paise": net,
        "dependents": deps,
        "policy": f"{POLICY_TEXT} {REGRET_TEXT}",
    }
    p = Preview(id=_id("pv_"), trip_id=trip.id, trip_version=trip.version, action=act,
                target_booking_id=b.id, payload=payload, net_paise=net, expires_at=expires)
    session.add(p)
    session.flush()

    approve_tool = "change_booking" if act == "change" else "cancel_booking"
    what_now = describe(old)
    summary = (f"Change {what_now} to {new_info['title']} ({new_info['starts']})."
               if act == "change" else f"Cancel {what_now} ({ist(item.starts_at)}).")
    out: dict[str, Any] = {
        "ok": True,
        "preview_id": p.id,
        "action": act,
        "summary": summary,
        "current_booking": booking_view(old),
        **({"new_option": {k: new_info[k] for k in ("title", "starts", "ends", "units")}
            | {"price": inr(charge)}} if new_info else {}),
        "refund": inr(refund.paise),
        "refund_reason": refund.reason,
        "refund_basis": basis["text"],
        "new_charge": inr(charge),
        "net": _net_text(net),
        "policy": f"{POLICY_TEXT} {REGRET_TEXT}",
        "trip_total_after": inr(after_net),
        "remaining_budget_after": inr(before.budget_paise - after_net),
        "preview_expires_at": ist(expires),
    }
    if deps:
        out["dependents_warning"] = (
            f"{len(deps)} item(s) depend on this booking and will not be changed automatically: "
            + "; ".join(d["what"] for d in deps) + ". Mention them to the user.")
    out["next_step"] = (
        f"Nothing has changed yet. Show the user this preview (what changes, the refund, the net "
        f"amount and the policy) and ask for a clear yes. Only then call {approve_tool}(trip_id, "
        f"preview_id='{p.id}') before {ist(expires)}.")
    out["changed"] = "Nothing yet: this is a preview."
    out["trip_total"] = inr(before.net_paise)
    out["remaining_budget"] = inr(before.remaining_paise)
    return out


# --- approve ---------------------------------------------------------------------


def approve(session: Session, *, trip_id: str, preview_id: str | None, action: str,
            now: datetime) -> tuple[str, bool]:
    """Apply a preview. Returns (receipt_id, duplicate)."""
    try:
        with session.begin_nested():
            session.execute(text("SET LOCAL lock_timeout = '2s'"))
            return _approve(session, trip_id=trip_id, preview_id=(preview_id or "").strip(),
                            action=action, now=now)
    except OperationalError as e:
        if getattr(e.orig, "sqlstate", None) in ("55P03", "57014"):
            raise busy_approving("change_booking" if action == "change"
                                 else "cancel_booking") from None
        raise


def _approve(session: Session, *, trip_id: str, preview_id: str, action: str,
             now: datetime) -> tuple[str, bool]:
    tool = "change_booking" if action == "change" else "cancel_booking"
    if not preview_id:
        raise DomainError(
            f"{tool} needs a preview_id. Run preview_change first, show the user the preview, "
            "and pass its preview_id here once they agree.",
            [f"Call preview_change(trip_id, booking_id, action='{action}')",
             "Call get_trip_summary to find the booking_id"],
        )
    trip = trips.lock(session, trip_id)
    p = session.scalar(select(Preview).where(Preview.id == preview_id)
                       .with_for_update().execution_options(populate_existing=True))
    if p is None or p.trip_id != trip.id:
        raise DomainError(f"I can't find preview '{preview_id}' for trip {trip.id}.",
                          ["Run preview_change again and use the preview_id it returns",
                           "Check the trip_id and preview_id were copied exactly"])
    if p.action == "book":
        raise DomainError(f"{p.id} is a booking confirmation, not a preview of a change or "
                          "cancellation.",
                          ["Pass it to book_item as confirmation_id, after the user says yes",
                           f"Run preview_change with action='{action}' for a {action}"])
    if p.action != action:
        other = "cancel_booking" if p.action == "cancel" else "change_booking"
        raise DomainError(f"Preview {p.id} is for a {p.action}, not a {action}.",
                          [f"Call {other} with this preview_id instead",
                           f"Run preview_change with action='{action}'"])
    if p.consumed_at is not None:
        return p.result_receipt_id, True
    if p.trip_version != trip.version:
        raise DomainError(
            f"This preview is out of date: the trip has changed since it was made (version "
            f"{p.trip_version} then, {trip.version} now). Nothing was changed.",
            ["Run preview_change again to see the current amounts",
             "Show the user the new preview before approving"],
        )
    if p.expires_at < now:  # usable up to and including its expiry time (B12)
        raise DomainError(f"This preview expired at {ist(p.expires_at)}. Nothing was changed.",
                          ["Run preview_change again (and search again if it was a change)",
                           "Show the user the new preview before approving"])

    old = session.get(Booking, p.target_booking_id, with_for_update=True)
    item = _item_of(session, old.id)
    old_lines = session.scalars(select(BookingLine).where(BookingLine.booking_id == old.id)).all()
    release = [(l.inventory_id, l.units) for l in old_lines]
    pay = p.payload
    receipt_id = rc.new_receipt_id()

    if action == "change":
        q_id = pay["new"]["quote_id"]
        new_lines = session.scalars(select(QuoteLine).where(QuoteLine.quote_id == q_id)
                                    .order_by(QuoteLine.inventory_id)).all()
        try:
            capacity.apply(session, capacity.net(
                take=[(l.inventory_id, l.units) for l in new_lines], release=release))
        except capacity.SoldOut as e:
            q = session.get(Quote, q_id)
            line = next(l for l in new_lines if l.inventory_id == e.inventory_id)
            err = _sold_out(session, q, line, now)
            raise DomainError(err.message + f" Booking {old.id} is unchanged.", err.alternatives) from None
        new_id = _id("bk_")
        session.add(Booking(id=new_id, trip_id=trip.id, quote_id=q_id, kind=old.kind,
                            total_paise=pay["charge_paise"]))
        session.flush()
        session.add_all(BookingLine(booking_id=new_id, inventory_id=l.inventory_id,
                                    unit_price_paise=l.unit_price_paise, units=l.units)
                        for l in new_lines)
        inv = session.execute(select(Inventory.title, Inventory.city_code, Inventory.origin_code,
                                     Inventory.starts_at, Inventory.ends_at)
                              .where(Inventory.id.in_([l.inventory_id for l in new_lines]))).all()
        item.booking_id = new_id
        item.label = _label(session.get(Quote, q_id), inv)
        item.city_code = inv[0].city_code
        item.starts_at = min(i.starts_at for i in inv)
        item.ends_at = max(i.ends_at for i in inv)
        if item.status == "disrupted" or (pay.get("refund_basis") or {}).get("disruption_id"):
            item.status = "repaired"
        old.status = "replaced"
        session.add(LedgerEntry(trip_id=trip.id, receipt_id=receipt_id, booking_id=new_id,
                                entry_type="charge", amount_paise=pay["charge_paise"]))
        result_booking = new_id
    else:
        capacity.apply(session, capacity.net(release=release))
        old.status = "cancelled"
        item.status = "cancelled"
        result_booking = old.id

    old.updated_at = func.now()
    if pay["refund_paise"] > 0:
        session.add(LedgerEntry(trip_id=trip.id, receipt_id=receipt_id, booking_id=old.id,
                                entry_type="refund", amount_paise=pay["refund_paise"]))
    trip.version += 1
    trip.updated_at = func.now()
    session.flush()
    itinerary.relink(session, trip.id)
    closed = disruptions.close_resolved(session, trip.id, item.id, receipt_id)  # D34

    body: dict[str, Any] = {
        "booking": rc.booking_snapshot(session, result_booking),
        "preview_id": p.id,
        "refund_paise": int(pay["refund_paise"]),
        "charge_paise": int(pay["charge_paise"]),
        "ledger": rc.ledger_snapshot(session, receipt_id),
        "totals": totals(session, trip.id).as_payload(),
        "trip_version": int(session.scalar(select(Trip.version).where(Trip.id == trip.id))),
    }
    if pay.get("refund_basis"):
        body["refund_basis"] = pay["refund_basis"]
    if closed:
        body["disruptions_closed"] = closed
    if action == "change":
        body["replaced_booking"] = {"id": old.id, "status": "replaced",
                                    "total_paise": int(old.total_paise)}
    rc.issue(session, trip_id=trip.id, receipt_id=receipt_id, action=action,
             booking_id=result_booking, body=body)
    p.consumed_at = func.now()
    p.result_receipt_id = receipt_id
    session.flush()
    return receipt_id, False


# --- reply after commit ------------------------------------------------------------


def reply(session: Session, receipt_id: str, duplicate: bool) -> dict[str, Any]:
    r = session.get(Receipt, receipt_id)
    if r is None or rc.compute_hash(r.prev_hash, r.payload) != r.hash:
        return {"ok": False,
                "error": "The change was written but its receipt did not verify on read-back.",
                "alternatives": ["Call verify_receipt with the receipt_id",
                                 "Call get_trip_summary to check the trip"]}
    p = session.get(Preview, r.payload["preview_id"])
    pay = p.payload
    b = rc.booking_snapshot(session, r.booking_id)
    tot = totals(session, r.trip_id)
    refund, charge = int(pay["refund_paise"]), int(pay["charge_paise"])
    old_what = describe(pay["booking"])
    if r.action == "change":
        message = (f"Changed {old_what} to {describe(b)}. Refund {inr(refund)}, new charge "
                   f"{inr(charge)}. {_net_text(charge - refund)}")
        changed = (f"Booking {pay['booking']['id']} replaced by {b['id']}: refund {inr(refund)}, "
                   f"charge {inr(charge)}.")
    else:
        message = f"Cancelled {old_what}. Refund {inr(refund)}. {pay['refund_reason']}"
        changed = f"Cancelled booking {b['id']}: refund {inr(refund)}."
    if duplicate:
        message = "This preview was already approved, so here is the original receipt. " \
                  "Nothing was changed again."
        changed = "Nothing (repeat of an earlier approval)."
    out: dict[str, Any] = {
        "ok": True,
        "duplicate": duplicate,
        "message": message,
        "booking": booking_view(b),
        "refund": inr(refund),
        "policy": pay["policy"],
        "receipt": receipt_view(r),
        "receipt_line": receipt_line(r.id, r.seq),
        "receipt_text": _receipt_text(session, r.id),
        "page": receipt_view(r)["page"],
    }
    if (pay.get("refund_basis") or {}).get("disruption_id"):
        out["refund_basis"] = pay["refund_basis"]["text"]
    if r.payload.get("disruptions_closed"):
        out["disruptions_closed"] = (
            f"This repair closed {', '.join(r.payload['disruptions_closed'])}: nothing it "
            "affected is at risk any more.")
    elif (pay.get("refund_basis") or {}).get("disruption_id"):
        out["disruptions_open"] = ("The disruption is still open. Call find_repairs(trip_id) "
                                   "for what is left to repair.")
    if pay.get("dependents") and r.action == "cancel":
        out["dependents_warning"] = (
            "These items depended on the cancelled booking and are still booked: "
            + "; ".join(d["what"] for d in pay["dependents"]) + ". Ask the user about them.")
    if tot.warning():
        out["budget_warning"] = tot.warning()
    out["next_step"] = write_next_step(r.id, r.seq, tot.warning() is not None)
    out["changed"] = changed
    out["trip_total"] = inr(tot.net_paise)
    out["remaining_budget"] = inr(tot.remaining_paise)
    return out
