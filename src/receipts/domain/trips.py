"""Trips: create, lock for writing, summarise, list the ledger (D6, D20)."""

from __future__ import annotations

import secrets
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from receipts.domain import receipts as rc
from receipts.domain.cities import BY_CODE, resolve_city
from receipts.domain.formatting import check_count, inr, ist, item_times
from receipts.domain.itinerary import MOVES
from receipts.domain.ledger import totals
from receipts.errors import DomainError
from receipts.models import Booking, LedgerEntry, Receipt, Trip, TripItem

MAX_BUDGET_RUPEES = 1_00_00_000  # ₹1 crore


def new_trip_id() -> str:
    return "trp_" + secrets.token_urlsafe(16)


def _unknown(trip_id: str) -> DomainError:
    return DomainError(
        f"I can't find trip '{trip_id}'. Trip ids look like trp_ followed by 22 characters "
        "and come from create_trip.",
        ["Check the trip_id was copied exactly",
         "Call create_trip to start a new trip"],
    )


def get(session: Session, trip_id: str) -> Trip:
    t = session.get(Trip, (trip_id or "").strip())
    if t is None:
        raise _unknown(trip_id)
    return t


def lock(session: Session, trip_id: str) -> Trip:
    """Fetch the trip with SELECT ... FOR UPDATE so writes to one trip run one at a time."""
    t = session.scalar(
        select(Trip).where(Trip.id == (trip_id or "").strip())
        .with_for_update().execution_options(populate_existing=True)
    )
    if t is None:
        raise _unknown(trip_id)
    return t


def create(session: Session, *, budget_rupees: float, travellers: int, home_city: str | None,
           label: str | None, preferences: str | None, now: datetime) -> str:
    """Create the trip and its first receipt. Returns the receipt id."""
    try:
        budget = float(budget_rupees)
    except (TypeError, ValueError):
        budget = -1
    if not (0 < budget <= MAX_BUDGET_RUPEES):
        raise DomainError(
            f"The budget must be an amount in rupees above 0 and up to "
            f"{inr(MAX_BUDGET_RUPEES * 100)}; got {budget_rupees!r}.",
            ["Ask the user for their total trip budget in rupees",
             "Use a rough figure such as 50000 and change it later"],
        )
    n = check_count(travellers, "travellers", 1, 9)
    prefs: dict[str, Any] = {"travellers": n}
    if home_city:
        prefs["home_city"] = resolve_city(home_city, "home city").code
    for key, value, cap in (("label", label, 80), ("notes", preferences, 500)):
        if value:
            v = " ".join(str(value).split())
            if len(v) > cap:
                raise DomainError(
                    f"The {key} is {len(v)} characters; keep it under {cap}.",
                    [f"Shorten the {key}", f"Leave the {key} out"],
                )
            prefs[key] = v

    trip_id = new_trip_id()
    session.add(Trip(id=trip_id, budget_paise=int(round(budget * 100)), preferences=prefs))
    session.flush()
    t = lock(session, trip_id)
    receipt_id = rc.new_receipt_id()
    rc.issue(session, trip_id=trip_id, receipt_id=receipt_id, action="create_trip",
             booking_id=None, body={
                 "trip": {"budget_paise": t.budget_paise, "preferences": t.preferences,
                          "status": t.status, "version": t.version},
                 "ledger": [],
                 "totals": totals(session, trip_id).as_payload(),
                 "trip_version": t.version,
             })
    return receipt_id


def _when(item: TripItem, origin_code: str | None = None) -> str:
    start, end = item_times(item.starts_at, item.ends_at, item.kind, item.city_code, origin_code)
    return f"{start} to {end}"


def _flight_origins(session: Session, booking_ids: list[str]) -> dict[str, str]:
    """booking_id -> origin city of its flight, in one query (local departure times, D49)."""
    from receipts.models import BookingLine, Inventory

    if not booking_ids:
        return {}
    return dict(session.execute(
        select(BookingLine.booking_id, Inventory.origin_code)
        .join(Inventory, Inventory.id == BookingLine.inventory_id)
        .where(BookingLine.booking_id.in_(booking_ids), Inventory.origin_code.is_not(None))
        .distinct()).all())


def summary(session: Session, trip_id: str, now: datetime | None = None) -> dict[str, Any]:
    from receipts.config import IST
    from receipts.domain import disruptions, regret

    now = now or datetime.now(IST)

    t = get(session, trip_id)
    delays = disruptions.delay_notes(session, t.id)
    latest_receipt = (
        select(Receipt.id).where(Receipt.booking_id == Booking.id)
        .order_by(Receipt.seq.desc()).limit(1).correlate(Booking).scalar_subquery()
    )
    rows = session.execute(
        select(TripItem, Booking, latest_receipt)
        .join(Booking, Booking.id == TripItem.booking_id, isouter=True)
        .where(TripItem.trip_id == t.id)
        .order_by(TripItem.starts_at)
    ).all()
    origins = _flight_origins(session, [b.id for i, b, _ in rows if b and i.kind in MOVES])
    items = []
    for item, booking, receipt_id in rows:
        entry = {
            "item_id": item.id,
            "kind": item.kind,
            "what": item.label,
            "city": BY_CODE[item.city_code].name,
            "when": _when(item, origins.get(booking.id) if booking else None),
            "status": item.status,
            "booking_id": booking.id if booking else None,
            "amount": inr(booking.total_paise) if booking else None,
            "receipt_id": receipt_id,
            "depends_on": item.depends_on,
        }
        if item.id in delays and item.status != "cancelled":
            entry["delay"] = delays[item.id]
        if booking is not None and booking.status in ("confirmed", "disrupted"):
            entry["cancellation"] = regret.booking_terms(session, booking, item, now)  # D40
        items.append(entry)
    tot = totals(session, t.id)
    n_receipts = session.scalar(select(func.count()).where(Receipt.trip_id == t.id))
    problems = rc.chain_problems(session, t.id)
    prefs = t.preferences or {}
    out: dict[str, Any] = {
        "ok": True,
        "source": "sample data",
        "trip_id": t.id,
        "label": prefs.get("label"),
        "travellers": prefs.get("travellers"),
        "home_city": BY_CODE[prefs["home_city"]].name if prefs.get("home_city") else None,
        "notes": prefs.get("notes"),
        "status": t.status,
        "version": t.version,
        "items": items,
        "item_count": sum(1 for i in items if i["status"] != "cancelled"),
        "cancelled_count": sum(1 for i in items if i["status"] == "cancelled"),
        "receipts": n_receipts,
        "receipt_chain": "intact" if not problems else "BROKEN: " + "; ".join(problems),
        "open_disruptions": disruptions.open_disruptions(session, t.id),
    }
    if out["open_disruptions"]:
        out["repair_hint"] = "Call find_repairs(trip_id) for the repair options, in order."
    if tot.warning():
        out["budget_warning"] = tot.warning()
    out.update(tot.display())
    return out


def ledger(session: Session, trip_id: str) -> dict[str, Any]:
    t = get(session, trip_id)
    receipts = session.scalars(
        select(Receipt).where(Receipt.trip_id == t.id).order_by(Receipt.seq)
    ).all()
    entries = session.scalars(
        select(LedgerEntry).where(LedgerEntry.trip_id == t.id).order_by(LedgerEntry.id)
    ).all()
    problems = rc.chain_problems(session, t.id)
    tot = totals(session, t.id)
    out: dict[str, Any] = {
        "ok": True,
        "trip_id": t.id,
        "receipt_chain": "intact" if not problems else "BROKEN: " + "; ".join(problems),
        "receipts": [
            {
                "seq": r.seq,
                "receipt_id": r.id,
                "action": r.action,
                "issued_at": ist(datetime.fromisoformat(r.payload["issued_at"])),
                "booking_id": r.booking_id,
                "hash": r.hash,
                "prev_hash": r.prev_hash,
            }
            for r in receipts
        ],
        "entries": [
            {
                "entry_id": e.id,
                "type": e.entry_type,
                "amount": inr(e.amount_paise),
                "amount_inr": e.amount_paise // 100,
                "booking_id": e.booking_id,
                "receipt_id": e.receipt_id,
                "at": ist(e.created_at),
            }
            for e in entries
        ],
        "check": (f"Charges {inr(tot.charged_paise)} minus refunds {inr(tot.refunded_paise)} "
                  f"= trip total {inr(tot.net_paise)}; budget {inr(tot.budget_paise)} leaves "
                  f"{inr(tot.remaining_paise)}."),
    }
    out.update(tot.display())
    return out
