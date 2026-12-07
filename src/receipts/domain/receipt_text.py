"""Human-readable receipts (D30).

Built on every request from rows re-read from the database: the receipt row, the live
booking rows, the ledger entries written with it, the trip and the preview behind a
change or cancel. No rendered text is ever stored. Each rendering also runs the same
checks as verify_receipt, so a tampered receipt says so at the top.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from receipts.domain import receipts as rc
from receipts.domain.booking import describe
from receipts.domain.formatting import inr, ist, item_times, redact_trip_id
from receipts.errors import DomainError
from receipts.models import Booking, Preview, Receipt, Trip

ACTION_TITLE = {
    "create_trip": "Trip created",
    "book": "Booking",
    "change": "Change",
    "cancel": "Cancellation",
    "reset_demo_data": "Demo reset",
    "disruption": "Disruption (simulated by break_my_trip, demo only)",
}


def _when(b: dict[str, Any]) -> str:
    item = b["item"]
    start, end = item_times(datetime.fromisoformat(item["starts_at"]),
                            datetime.fromisoformat(item["ends_at"]), b.get("kind", ""),
                            item.get("city_code"), item.get("origin_code"))
    return f"{start} to {end}"


def _booking_lines(session: Session, booking_id: str, verb: str) -> list[str]:
    if session.get(Booking, booking_id) is None:
        return [f"{verb}: booking {booking_id} (no longer in the database)"]
    b = rc.booking_snapshot(session, booking_id)
    return [
        f"{verb}: {describe(b)}",
        f"  When: {_when(b)}",
        f"  Booking id: {b['id']} (status now: {b['status']})",
    ]


def _disruption_lines(session: Session, r: Receipt, p: dict[str, Any]) -> list[str]:
    from receipts.domain.disruptions import KIND_TEXT, _hours

    d = p["disruption"]
    out = [f"Disruption: {d['id']}, {KIND_TEXT[d['kind']]} (simulated)"]
    out += _booking_lines(session, r.booking_id, "Affected")
    if d.get("delay_minutes"):
        new, old = d["new"], d["scheduled"]
        out.append(f"  Delayed by {_hours(d['delay_minutes'])}: now "
                   f"{ist(datetime.fromisoformat(new['starts_at']))} to "
                   f"{ist(datetime.fromisoformat(new['ends_at']))} (scheduled "
                   f"{ist(datetime.fromisoformat(old['starts_at']))} to "
                   f"{ist(datetime.fromisoformat(old['ends_at']))})")
    if p.get("at_risk"):
        out.append("At risk:")
        out += [f"  {x['what']}: {x['reason']}" for x in p["at_risk"]]
    else:
        out.append("At risk: nothing else on the trip.")
    out += [
        "No money moved. Repair options: find_repairs(trip_id).",
        "Demo-only: break_my_trip simulates the disruption; refunds that follow are sample-data "
        "refunds for the demo.",
    ]
    return out


def _terms_lines(p: dict) -> list[str]:
    """D40: the cancellation terms as booked, and the confirmation, both from the hashed body."""
    out: list[str] = []
    t = p.get("cancellation")
    if t:
        out += [
            f"Free cancellation until: {t['free_cancellation_until'] or 'none left'}",
            f"Refund if cancelled at booking time: {t['refund_if_cancelled_now']} "
            f"({t['basis']})",
            f"Regret window: {t['regret_window']}",
            f"After that: {t['after_that']}",
        ]
    c = p.get("confirmation")
    if c:
        out.append(
            f"Confirmed: details and terms returned at "
            f"{ist(datetime.fromisoformat(c['terms_shown_at']))} with {c['confirmation_id']}; "
            f"booked with that confirmation at {ist(datetime.fromisoformat(c['confirmed_at']))}. "
            "This shows the terms were returned before booking, not that the user said yes.")
    return out


def receipt_text(session: Session, receipt_id: str) -> str:
    r = session.get(Receipt, (receipt_id or "").strip())
    if r is None:
        raise DomainError(
            f"I can't find receipt '{receipt_id}'. Receipt ids look like rc_ followed by 16 "
            "characters and come back from every write.",
            ["Check the receipt_id was copied exactly",
             "Call get_ledger(trip_id) to list every receipt for the trip"],
        )
    check = rc.verify(session, r.id)
    p = r.payload or {}
    trip = session.get(Trip, r.trip_id)
    label = (trip.preferences or {}).get("label") if trip else None
    entries = rc.ledger_snapshot(session, r.id)
    charge = sum(e["amount_paise"] for e in entries if e["entry_type"] == "charge")
    refund = sum(e["amount_paise"] for e in entries if e["entry_type"] == "refund")

    out: list[str] = []
    if not check["valid"]:
        out += ["WARNING: THIS RECEIPT DOES NOT CHECK OUT.", check["summary"], ""]
    out += [
        "RECEIPT - Receipts, Not Promises (sample data)",
        f"Trip: {redact_trip_id(r.trip_id)}" + (f' ("{label}")' if label else ""),
        f"Receipt #{r.seq} in this trip's chain: {r.id}",
        f"Action: {ACTION_TITLE.get(r.action, r.action)}",
        f"Time: {ist(datetime.fromisoformat(p['issued_at']))}" if p.get("issued_at") else "Time: unknown",
    ]

    policy = None
    if r.action == "create_trip":
        out.append(f"Budget: {inr(p['trip']['budget_paise'])} for "
                   f"{p['trip']['preferences'].get('travellers', 1)} traveller(s)")
    elif r.action == "book":
        out += _booking_lines(session, r.booking_id, "Booked")
        out += _terms_lines(p)
    elif r.action in ("change", "cancel"):
        preview = session.get(Preview, p.get("preview_id"))
        if r.action == "change":
            old_id = (p.get("replaced_booking") or {}).get("id")
            out += _booking_lines(session, old_id, "Changed from")
            out += _booking_lines(session, r.booking_id, "Changed to")
        else:
            out += _booking_lines(session, r.booking_id, "Cancelled")
        if preview is not None:
            out.append(f"Refund rule applied: {preview.payload.get('refund_reason')}")
            policy = preview.payload.get("policy")
        if p.get("refund_basis"):
            out.append(f"Refund basis: {p['refund_basis']['text']}")
        if p.get("disruptions_closed"):
            out.append("Disruption(s) closed by this repair: "
                       + ", ".join(p["disruptions_closed"]) + " (nothing left at risk)")
    elif r.action == "disruption":
        out += _disruption_lines(session, r, p)
    elif r.action == "reset_demo_data":
        reset = p.get("reset", {})
        prev = p.get("previous_chain", {})
        out += [
            f"Reset: {reset.get('bookings', 0)} booking(s) removed, "
            f"{reset.get('units_released', 0)} seat(s)/room(s)/spot(s) given back.",
            f"Previous chain: {prev.get('length', 0)} receipt(s), last hash "
            f"{prev.get('last_hash', '-')}",
            "Demo-only: the old receipts were deleted and can no longer be verified.",
        ]

    totals = p.get("totals", {})
    out += [
        f"Charge: {inr(charge)}",
        f"Refund: {inr(refund)}",
        f"Net: {inr(charge - refund)}",
    ]
    if totals:
        out.append(f"Trip total after: {inr(totals['net_paise'])} of "
                   f"{inr(totals['budget_paise'])} budget ({inr(totals['remaining_paise'])} left)")
    if policy:
        out.append(f"Policy: {policy}")
    out += [
        f"Hash: {r.hash}",
        f"Previous hash: {r.prev_hash}",
        f"Re-read from the database at {ist(rc.db_now(session))}.",
        f'Check it: verify_receipt("{r.id}")',
    ]
    return "\n".join(out)
