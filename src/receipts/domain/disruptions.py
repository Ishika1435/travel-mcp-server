"""break_my_trip and find_repairs (D31-D36).

A disruption is a row plus a receipt. Cancelled, unavailable and closed bookings become
`disrupted`. A delay changes nothing that earlier receipts hash or verify against: its new
times live only in the disruption's details and are laid over the trip item when reading
(D32).

What is at risk is never stored as truth. assess() works it out again from current rows on
every call, so find_repairs, preview_change (refund basis, D33) and the closure check in an
approved repair (D34) all see the same picture. find_repairs only writes quotes.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from receipts.config import IST
from receipts.domain import itinerary, trips
from receipts.domain import quotes as quote_mod
from receipts.domain import receipts as rc
from receipts.domain.cities import BY_CODE
from receipts.domain.formatting import (
    check_choice, check_count, day_label, horizon_end, inr, ist, ist_time,
)
from receipts.domain.itinerary import ARRIVALS, first_night, is_late_arrival, lands_for_stay
from receipts.domain.inventory import Offer, SyntheticProvider
from receipts.domain.ledger import Totals, totals
from receipts.domain.policy import Refund, refund_for
from receipts.errors import DomainError
from receipts.models import Booking, BookingLine, Disruption, Inventory, Receipt, Trip, TripItem

KIND_OF = {
    "flight_cancelled": "flight",
    "flight_delayed": "flight",
    "stay_unavailable": "stay",
    "activity_closed": "activity",
}
CANCEL_KINDS = ("flight_cancelled", "stay_unavailable", "activity_closed")
KIND_TEXT = {
    "flight_cancelled": "flight cancelled by the airline",
    "flight_delayed": "flight delayed by the airline",
    "stay_unavailable": "stay unavailable: the hotel can't honour the booking",
    "activity_closed": "activity closed by the operator",
}
FULL_REFUND_DELAY_MINUTES = 3 * 60
MAX_OPTIONS = 3
DEMO_ONLY = ("break_my_trip is a demo tool: the disruption is simulated on this trip only, and "
             "the refunds that follow from it are sample-data refunds for the demo, not real "
             "money. Real inventory and other trips are not affected.")
SHOW_RECEIPT = ("Show receipt_text to the user in full, including the last lines (hash, "
                "previous hash, re-read time and the verify_receipt line), and give the page "
                "link.")


def _id(prefix: str) -> str:
    return prefix + secrets.token_urlsafe(9)


def _day(dt: datetime) -> date:
    return dt.astimezone(IST).date()


def _hours(minutes: int) -> str:
    h, m = divmod(int(minutes), 60)
    return f"{h} hour{'s' if h != 1 else ''}" + (f" {m} min" if m else "")


# --- the trip as it is now, with delays laid over -----------------------------------


@dataclass
class View:
    item: TripItem
    state: str  # live | broken (provider disruption, not yet repaired) | gone (cancelled)
    starts_at: datetime
    ends_at: datetime
    delay: dict[str, Any] | None = None


@dataclass
class Risk:
    item_id: str
    reason: str


@dataclass
class Assessment:
    disruption: Disruption
    root: View
    root_state: str  # broken | delayed | resolved
    watch_ids: list[str]
    at_risk: list[Risk] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def needs_action(self) -> bool:
        return self.root_state == "broken" or bool(self.at_risk)


def _load(session: Session, trip_id: str) -> tuple[dict[str, View], list[Disruption]]:
    items = session.scalars(
        select(TripItem).where(TripItem.trip_id == trip_id)
        .execution_options(populate_existing=True)).all()
    status = dict(session.execute(
        select(Booking.id, Booking.status).where(Booking.trip_id == trip_id)).all())
    drs = session.scalars(
        select(Disruption).where(Disruption.trip_id == trip_id)
        .order_by(Disruption.created_at, Disruption.id)
        .execution_options(populate_existing=True)).all()
    delays = {d.details["booking_id"]: d for d in drs if d.kind == "flight_delayed"}
    views: dict[str, View] = {}
    for it in items:
        if it.status == "cancelled":
            state = "gone"
        elif status.get(it.booking_id) == "disrupted":
            state = "broken"
        else:
            state = "live"
        d = delays.get(it.booking_id)
        if d is not None:
            views[it.id] = View(it, state, datetime.fromisoformat(d.details["new"]["starts_at"]),
                                datetime.fromisoformat(d.details["new"]["ends_at"]),
                                {"disruption_id": d.id, "minutes": d.details["delay_minutes"]})
        else:
            views[it.id] = View(it, state, it.starts_at, it.ends_at)
    return views, list(drs)


def _children(views: dict[str, View], item_id: str) -> list[str]:
    out, todo = [], [item_id]
    while todo:
        cur = todo.pop()
        for v in views.values():
            if v.item.depends_on == cur and v.item.id not in out:
                out.append(v.item.id)
                todo.append(v.item.id)
    return out


def _flights_into(views: dict[str, View], city: str) -> list[View]:
    """Live arrivals into the city: flights, and trains and buses (D58)."""
    return [v for v in views.values()
            if v.item.kind in ARRIVALS and v.state == "live" and v.item.city_code == city]


def _stay_risk(stay: View, root: View, views: dict[str, View]) -> str | None:
    ci = _day(stay.starts_at)
    city = BY_CODE[stay.item.city_code].name
    ok = [f for f in _flights_into(views, stay.item.city_code)
          if lands_for_stay(f.ends_at, stay.starts_at)]
    if ok:
        return None
    if root.item.kind == "flight" and root.item.city_code == stay.item.city_code:
        if root.state == "broken":
            return (f"Its flight ({root.item.label}) was cancelled by the airline and hasn't been "
                    "replaced yet.")
        if root.state == "gone":
            return (f"Its flight ({root.item.label}) was cancelled, and nothing else on this trip "
                    f"reaches {city} by {day_label(ci)}.")
        if _day(root.ends_at) > ci:
            return (f"Its flight now lands {ist(root.ends_at)}, after the check-in day "
                    f"({day_label(ci)}) and later than 06:00 IST the next morning, so the "
                    "first night is no longer used.")
        return (f"Its flight now lands {ist(root.ends_at)}, more than a day before the "
                f"check-in day ({day_label(ci)}).")
    return f"No flight on this trip reaches {city} on {day_label(ci)} or the day before."


def _late_check_in(stay: View, views: dict[str, View]) -> str | None:
    """A plain note when the only flight that gets the traveller to this stay lands after
    midnight: the room for the check-in night is still needed, nothing needs changing."""
    serving = [f for f in _flights_into(views, stay.item.city_code)
               if lands_for_stay(f.ends_at, stay.starts_at)]
    if not serving or not all(is_late_arrival(f.ends_at, stay.starts_at) for f in serving):
        return None
    lands = min(serving, key=lambda f: f.ends_at).ends_at
    return (f"{stay.item.label}: the flight now lands {ist(lands)}, after midnight, so the "
            f"room for the night of {day_label(_day(stay.starts_at))} is still needed and "
            f"nothing needs changing. It needs a late check-in, around {ist_time(lands)} IST.")


def _activity_risk(act: View, root: View, views: dict[str, View],
                   stay_risk: dict[str, str]) -> str | None:
    start, city = act.starts_at, act.item.city_code
    if (root.item.kind == "flight" and root.item.city_code == city and root.state == "live"
            and root.ends_at > start - timedelta(hours=1)):
        rel = "after it starts" if root.ends_at >= start else "less than an hour before it starts"
        return f"Its flight now lands {ist(root.ends_at)}, {rel} ({ist(start)})."
    covering = [v for v in views.values()
                if v.item.kind == "stay" and v.item.city_code == city and v.state != "gone"
                and v.starts_at <= start < v.ends_at]
    # D45: the stay this disruption broke always flags the activities during it, even when a
    # flight lands that day in time for the activity itself (the check below).
    if any(v.item.id == root.item.id and v.state == "broken" for v in covering):
        return f"Its stay ({root.item.label}) is unavailable: the hotel can't honour it."
    if any(v.state == "live" and v.item.id not in stay_risk for v in covering):
        return None
    if any(f for f in _flights_into(views, city)
           if _day(f.ends_at) == _day(start) and f.ends_at <= start - timedelta(hours=1)):
        return None
    for v in covering:
        if v.state == "broken":
            if v.item.id != root.item.id:
                return None  # another disruption broke this stay; it owns this activity
            return f"Its stay ({v.item.label}) is unavailable: the hotel can't honour it."
        if v.item.id in stay_risk:
            return f"Its stay ({v.item.label}) is at risk: {stay_risk[v.item.id]}"
    if root.item.kind == "flight" and root.state == "broken" and root.item.city_code == city:
        return (f"Its flight ({root.item.label}) was cancelled by the airline and hasn't been "
                "replaced yet.")
    return (f"No stay on this trip covers it any more, and no flight reaches "
            f"{BY_CODE[city].name} at least an hour before it starts.")


def _assess(views: dict[str, View], drs: list[Disruption]) -> list[Assessment]:
    out = []
    for d in drs:
        if d.repaired_at is not None or d.trip_item_id not in views:
            continue
        root = views[d.trip_item_id]
        if root.state == "gone" or root.item.booking_id != d.details["booking_id"]:
            root_state = "resolved"
        elif root.state == "broken":
            root_state = "broken"
        elif d.kind == "flight_delayed":
            root_state = "delayed"
        else:
            root_state = "resolved"
        watch = list(d.details.get("watch", []))
        watch += [i for i in _children(views, root.item.id) if i not in watch]
        watch = [i for i in watch if i != root.item.id and i in views]
        a = Assessment(d, root, root_state, watch)
        # A broken item is the root of its own open disruption: that one assesses it.
        live = [views[i] for i in watch if views[i].state not in ("gone", "broken")]
        stay_risk: dict[str, str] = {}
        for v in sorted((v for v in live if v.item.kind == "stay"), key=lambda v: v.starts_at):
            reason = _stay_risk(v, root, views)
            if reason:
                stay_risk[v.item.id] = reason
                a.at_risk.append(Risk(v.item.id, reason))
            else:
                note = _late_check_in(v, views)
                if note:
                    a.notes.append(note)
        for v in sorted((v for v in live if v.item.kind == "activity"), key=lambda v: v.starts_at):
            reason = _activity_risk(v, root, views, stay_risk)
            if reason:
                a.at_risk.append(Risk(v.item.id, reason))
        out.append(a)
    return out


def assess(session: Session, trip_id: str) -> list[Assessment]:
    views, drs = _load(session, trip_id)
    return _assess(views, drs)


# --- who pays (D33) ----------------------------------------------------------------


def _basis(assessments: list[Assessment], booking: Booking, item: TripItem,
           now: datetime) -> tuple[Refund, dict[str, Any]]:
    total = int(booking.total_paise)
    full = f"full refund of {inr(total)}, overriding the 48-hour rule"
    own = [a for a in assessments if a.disruption.details["booking_id"] == booking.id]
    own.sort(key=lambda a: a.disruption.kind != "flight_delayed", reverse=True)  # cancels first
    for a in own:
        d = a.disruption
        if d.kind in CANCEL_KINDS:
            return (Refund(total, 100, f"Provider disruption {d.id} ({KIND_TEXT[d.kind]}): {full}."),
                    {"type": "provider_disruption", "disruption_id": d.id,
                     "text": f"provider disruption {d.id} ({KIND_TEXT[d.kind]}): full refund"})
        minutes = int(d.details["delay_minutes"])
        if minutes >= FULL_REFUND_DELAY_MINUTES:
            return (Refund(total, 100, f"Provider delay of {_hours(minutes)} ({d.id}) is 3 hours "
                                       f"or more: {full}."),
                    {"type": "provider_delay", "disruption_id": d.id,
                     "text": f"provider delay of {_hours(minutes)} ({d.id}), 3 hours or more: "
                             "full refund"})
        base = refund_for(total, item.starts_at, now)
        return (Refund(base.paise, base.percent,
                       f"The delay of {_hours(minutes)} ({d.id}) is under 3 hours, so the standard "
                       f"policy applies. {base.reason}"),
                {"type": "policy", "disruption_id": d.id,
                 "text": f"delay of {_hours(minutes)} ({d.id}) is under 3 hours, so the standard "
                         "48-hour policy applies"})
    for a in assessments:
        for r in a.at_risk:
            if r.item_id == item.id:
                d = a.disruption
                return (Refund(total, 100, f"Knock-on from provider disruption {d.id}: {r.reason} "
                                           f"So the {full}."),
                        {"type": "knock_on", "disruption_id": d.id,
                         "text": f"knock-on from provider disruption {d.id}: full refund"})
    return refund_for(total, item.starts_at, now), {
        "type": "policy", "disruption_id": None, "text": "standard 48-hour policy"}


def refund_basis(session: Session, trip_id: str, booking: Booking, item: TripItem,
                 now: datetime) -> tuple[Refund, dict[str, Any]]:
    """Disruption rules (D33) first, then the regret window (D40), then the 48-hour policy."""
    from receipts.domain import regret

    refund, basis = _basis(assess(session, trip_id), booking, item, now)
    return regret.apply(session, booking, item, now, refund, basis)


def is_cancelled_inventory(session: Session, trip_id: str, booking_id: str) -> set[str]:
    """Inventory rows of a booking the provider cancelled: never offered back as its repair."""
    for a in assess(session, trip_id):
        d = a.disruption
        if d.details["booking_id"] == booking_id and d.kind in CANCEL_KINDS:
            return set(session.scalars(select(BookingLine.inventory_id)
                                       .where(BookingLine.booking_id == booking_id)))
    return set()


# --- closure: only inside an approved repair (D34) -------------------------------------


def close_resolved(session: Session, trip_id: str, item_id: str, receipt_id: str) -> list[str]:
    closed = []
    for a in assess(session, trip_id):
        touched = item_id == a.disruption.trip_item_id or item_id in a.watch_ids
        if touched and a.root_state != "broken" and not a.at_risk:
            a.disruption.repaired_at = func.now()
            a.disruption.repair_summary = {"receipt_id": receipt_id, "item_id": item_id}
            closed.append(a.disruption.id)
    session.flush()
    return sorted(closed)


# --- break_my_trip -------------------------------------------------------------------


def _busy() -> DomainError:
    return DomainError(
        "The server is busy finishing another change to this trip. Nothing was changed.",
        ["Wait a moment and call break_my_trip again (it is safe to retry)",
         "Call get_trip_summary to see the trip as it is now"],
    )


def break_trip(session: Session, *, trip_id: str, booking_id: str, kind: str,
               delay_hours: int | None, now: datetime) -> tuple[str, bool]:
    """Simulate a provider disruption. Returns (receipt_id, duplicate)."""
    k = check_choice(kind, "kind", tuple(KIND_OF))
    try:
        with session.begin_nested():
            session.execute(text("SET LOCAL lock_timeout = '2s'"))
            return _break(session, trip_id, (booking_id or "").strip(), k, delay_hours, now)
    except OperationalError as e:
        if getattr(e.orig, "sqlstate", None) in ("55P03", "57014"):
            raise _busy() from None
        raise


def _break(session: Session, trip_id: str, booking_id: str, k: str, delay_hours: int | None,
           now: datetime) -> tuple[str, bool]:
    trip = trips.lock(session, trip_id)
    b = session.get(Booking, booking_id)
    if b is None or b.trip_id != trip.id:
        raise DomainError(
            f"Trip {trip.id} has no booking '{booking_id}'. break_my_trip only works on this "
            "trip's own bookings.",
            ["Call get_trip_summary to list this trip's bookings and their booking_id",
             "Check the trip_id and booking_id were copied exactly"],
        )
    if k == "flight_delayed" and delay_hours is not None:
        check_count(delay_hours, "delay hours", 1, 24)  # a bad value is refused as such first
    mine = session.scalars(select(Disruption).where(
        Disruption.trip_id == trip.id,
        Disruption.details["booking_id"].astext == b.id)).all()
    for d in mine:
        if d.kind == k and (d.repaired_at is None or k == "flight_delayed"):
            if k == "flight_delayed" and delay_hours is not None and (
                    delay_hours * 60 != d.details["delay_minutes"]):
                raise DomainError(
                    f"This flight is already delayed by {_hours(d.details['delay_minutes'])}. "
                    "A second, different delay cannot be added. Use the existing disruption "
                    f"({d.id}) or reset the trip. Nothing was changed.",
                    ["Call find_repairs(trip_id) to see what the existing delay affects",
                     "Call reset_demo_data(trip_id) to clear the trip and start again"],
                )
            return d.details["receipt_id"], True
    blocking = [d for d in mine if d.repaired_at is None
                and not (d.kind == "flight_delayed" and k == "flight_cancelled")]
    if blocking:
        d = blocking[0]
        raise DomainError(
            f"Booking {b.id} is already disrupted ({d.kind}, {d.id}). Repair it first; nothing "
            "was changed.",
            ["Call find_repairs(trip_id) to see the repair options",
             "Break a different booking instead"],
        )
    if b.status != "confirmed":
        raise DomainError(
            f"Booking {b.id} is already {b.status}, so there is nothing to break.",
            ["Call get_trip_summary to find the trip's current booking_ids",
             "Break one of the confirmed bookings instead"],
        )
    need = KIND_OF[k]
    if b.kind not in KIND_OF.values():  # D58: trains, buses and cabs can't be broken (yet)
        raise DomainError(
            f"break_my_trip simulates flight, stay and activity disruptions only; {b.id} is a "
            f"{b.kind}. Nothing was changed.",
            ["Break a flight, stay or activity booking of this trip instead",
             f"To drop this {b.kind}, use preview_change with action='cancel'"])
    if b.kind != need:
        fits = [x for x, v in KIND_OF.items() if v == b.kind]
        raise DomainError(
            f"kind '{k}' applies to a {need} booking, but {b.id} is a {b.kind}.",
            [f"For this {b.kind}, use kind={' or '.join(repr(x) for x in fits)}",
             f"Call get_trip_summary to find the {need} booking_id"],
        )
    item = session.scalar(select(TripItem).where(TripItem.booking_id == b.id))
    if item.starts_at <= now:
        raise DomainError(
            f"{item.label} has already started, so break_my_trip can't disrupt it.",
            ["Break a booking that hasn't started yet",
             "Call get_trip_summary to see the trip's bookings"],
        )
    minutes = None
    if k == "flight_delayed":
        minutes = check_count(delay_hours, "delay hours", 1, 24) * 60
    elif delay_hours not in (None, 0):
        raise DomainError(
            f"delay_hours only applies to kind='flight_delayed', not '{k}'.",
            [f"Leave delay_hours out for {k}",
             "Use kind='flight_delayed' with delay_hours from 1 to 24"],
        )

    receipt_id, did = rc.new_receipt_id(), _id("dr_")
    details: dict[str, Any] = {
        "booking_id": b.id,
        "receipt_id": receipt_id,
        "watch": [w.id for w in itinerary.descendants(session, item.id)],
        "scheduled": {"starts_at": rc.iso(item.starts_at), "ends_at": rc.iso(item.ends_at)},
    }
    if minutes:
        shift = timedelta(minutes=minutes)
        details["delay_minutes"] = minutes
        details["new"] = {"starts_at": rc.iso(item.starts_at + shift),
                          "ends_at": rc.iso(item.ends_at + shift)}
    session.add(Disruption(id=did, trip_id=trip.id, trip_item_id=item.id, kind=k,
                           details=details))
    if k in CANCEL_KINDS:
        b.status = "disrupted"
        b.updated_at = func.now()
        item.status = "disrupted"
    trip.version += 1
    trip.updated_at = func.now()
    session.flush()

    a = next(x for x in assess(session, trip.id) if x.disruption.id == did)
    labels = {i.id: i.label for i in session.scalars(
        select(TripItem).where(TripItem.trip_id == trip.id))}
    rc.issue(session, trip_id=trip.id, receipt_id=receipt_id, action="disruption",
             booking_id=b.id, body={
                 "disruption": {"id": did, "kind": k, "item_id": item.id,
                                "delay_minutes": minutes, "scheduled": details["scheduled"],
                                "new": details.get("new"), "simulated": True},
                 "booking": rc.booking_snapshot(session, b.id),
                 "at_risk": [{"item_id": r.item_id, "what": labels[r.item_id],
                              "reason": r.reason} for r in a.at_risk],
                 "ledger": [],
                 "totals": totals(session, trip.id).as_payload(),
                 "trip_version": int(session.scalar(select(Trip.version)
                                                    .where(Trip.id == trip.id))),
             })
    return receipt_id, False


def break_reply(session: Session, receipt_id: str, duplicate: bool) -> dict[str, Any]:
    from receipts.domain.booking import booking_view, receipt_line, receipt_view
    from receipts.domain.receipt_text import receipt_text

    r = session.get(Receipt, receipt_id)
    if r is None or rc.compute_hash(r.prev_hash, r.payload) != r.hash:
        return {"ok": False,
                "error": "The disruption was written but its receipt did not verify on read-back.",
                "alternatives": ["Call verify_receipt with the receipt_id",
                                 "Call get_trip_summary to check the trip"]}
    p = r.payload
    d = p["disruption"]
    tot = totals(session, r.trip_id)
    b = rc.booking_snapshot(session, r.booking_id)
    what = b["item"]["title"]
    if d["kind"] == "flight_delayed":
        message = (f"Simulated: {what} is delayed by {_hours(d['delay_minutes'])}. It now "
                   f"departs {ist(datetime.fromisoformat(d['new']['starts_at']))} and lands "
                   f"{ist(datetime.fromisoformat(d['new']['ends_at']))}.")
    else:
        message = f"Simulated: {KIND_TEXT[d['kind']]} for {what}."
    if p["at_risk"]:
        message += f" {len(p['at_risk'])} other item(s) are now at risk."
    elif d["kind"] == "flight_delayed":
        message += " Nothing else on the trip is at risk: no action is needed."
    if duplicate:
        message = ("This booking already has that disruption, so here is the original receipt. "
                   "Nothing was changed again.")
    out: dict[str, Any] = {
        "ok": True,
        "duplicate": duplicate,
        "message": message,
        "disruption_id": d["id"],
        "kind": d["kind"],
        "booking": booking_view(b),
        "at_risk": p["at_risk"],
        "money": "No money moved. Refunds happen only through a repair you approve.",
        "demo_only": DEMO_ONLY,
        "receipt": receipt_view(r),
        "receipt_line": receipt_line(r.id, r.seq),
        "receipt_text": receipt_text(session, r.id),
        "page": receipt_view(r)["page"],
        "next_step": (f"{SHOW_RECEIPT} Tell the user this is a simulated, demo-only disruption. "
                      "Then call find_repairs(trip_id) to see the real repair options, in order."),
        "changed": ("Nothing (repeat of an earlier disruption)." if duplicate else
                    f"Disruption {d['id']} recorded on booking {b['id']}; no money moved."),
        "trip_total": inr(tot.net_paise),
        "remaining_budget": inr(tot.remaining_paise),
    }
    return out


# --- find_repairs ------------------------------------------------------------------


@dataclass
class _Cand:
    offer: Offer
    price: int
    fits: bool
    rank: tuple


def _held_inventory(session: Session, trip_id: str) -> set[str]:
    return set(session.scalars(
        select(BookingLine.inventory_id).join(Booking, Booking.id == BookingLine.booking_id)
        .where(Booking.trip_id == trip_id, Booking.status.in_(("confirmed", "disrupted")))))


def _in_window(d: date, now: datetime) -> bool:
    """Bookable: today up to the rolling horizon (D49)."""
    return _day(now) <= d <= horizon_end(now)


def _flight_offers(p: SyntheticProvider, origin: str, dest: str, day: date, units: int,
                   now: datetime, latest_arrival: datetime | None) -> list[Offer]:
    out = []
    for k in (0, -1, 1, -2, 2):
        d = day + timedelta(days=k)
        if not _in_window(d, now):
            continue
        for o in p.flights(origin, dest, d, units, now, None):
            if latest_arrival is None or o.ends_at < latest_arrival:
                out.append(o)
    return out


def _option(o: Offer, q: Any, refund: int, tot: Totals) -> dict[str, Any]:
    after = tot.net_paise - refund + o.total_paise
    net = o.total_paise - refund
    if o.kind == "flight":
        what = (f"{o.title}, {BY_CODE[o.origin_code].name} to {BY_CODE[o.city_code].name}, "
                f"{o.units} passenger(s)")
    elif o.kind == "stay":
        what = f"{o.title}, {len(o.lines)} night(s), {o.units} room(s)"
    else:
        what = f"{o.title}, {o.units} participant(s)"
    from receipts.domain.formatting import item_times

    start, end = item_times(o.starts_at, o.ends_at, o.kind, o.city_code, o.origin_code)
    return {
        "quote_id": q.id,
        "what": what,
        "when": f"{start} to {end}",
        "price": inr(o.total_paise),
        "net_paise": net,
        "refund_back": inr(refund),
        "net_cost": (f"pay {inr(net)} more" if net > 0 else
                     f"get {inr(-net)} back" if net < 0 else "no money changes hands"),
        "trip_total_after": inr(after),
        "remaining_budget_after": inr(tot.budget_paise - after),
        "fits_budget": after <= tot.budget_paise,
        "quote_expires_at": ist(q.expires_at),
    }


def _pick(cands: list[_Cand]) -> tuple[list[_Cand], list[_Cand]]:
    cands = sorted(cands, key=lambda c: c.rank)
    fit = [c for c in cands if c.fits][:MAX_OPTIONS]
    over = [c for c in cands if not c.fits][:MAX_OPTIONS]
    return fit, over


def _booking_inventory(session: Session, booking_id: str) -> list[Inventory]:
    return list(session.scalars(
        select(Inventory).join(BookingLine, BookingLine.inventory_id == Inventory.id)
        .where(BookingLine.booking_id == booking_id).order_by(Inventory.starts_at)))


def _units(session: Session, booking_id: str) -> int:
    return int(session.scalar(select(BookingLine.units)
                              .where(BookingLine.booking_id == booking_id).limit(1)))


def _arrival_into(views: dict[str, View], root: View, city: str) -> View | None:
    if root.item.kind == "flight" and root.item.city_code == city and root.state == "live":
        return root
    live = _flights_into(views, city)
    return max(live, key=lambda f: f.ends_at) if live else None


def _step(session: Session, *, trip: Trip, a: Assessment, view: View, role: str, why: str,
          views: dict[str, View], assessments: list[Assessment], held: set[str],
          tot: Totals, now: datetime) -> dict[str, Any]:
    item = view.item
    b = session.get(Booking, item.booking_id)
    refund_rule, basis = _basis(assessments, b, item, now)
    refund = refund_rule.paise
    units = _units(session, b.id)
    inv = _booking_inventory(session, b.id)
    p = SyntheticProvider(session)
    city = BY_CODE[item.city_code].name
    cands: list[_Cand] = []
    reasons: list[str] = []
    could: list[str] = []
    waiting = None
    is_root = item.id == a.root.item.id
    root_label = f"the {a.root.item.kind} ({a.root.item.label})"
    # The disrupted booking's own rows are never offered back as its repair; a knock-on may
    # reuse its own rows (the same hotel with check-in moved, D35).
    own = {l.id for l in inv}
    blocked = held if is_root else held - own

    def add(offers: list[Offer], rank_extra) -> None:
        for o in offers:
            if any(l.inventory_id in blocked for l in o.lines):
                continue
            after = tot.net_paise - refund + o.total_paise
            fits = after <= tot.budget_paise
            cands.append(_Cand(o, o.total_paise, fits, (not fits, *rank_extra(o), o.total_paise)))

    root = a.root
    if item.kind == "flight":
        origin, dest = inv[0].origin_code, inv[0].city_code
        latest = view.ends_at if role == "delayed" else None
        add(_flight_offers(p, origin, dest, _day(item.starts_at), units, now, latest),
            lambda o: (abs((o.starts_at - item.starts_at).total_seconds()),))
        if not cands:
            days = [_day(item.starts_at) + timedelta(days=k) for k in range(-7, 8)]
            days = [d for d in days if _in_window(d, now)]
            found = p.flight_days_with_seats(origin, dest, days, units, now)
            if role == "delayed":
                reasons.append(f"No {BY_CODE[origin].name} to {city} flight lands before "
                               f"{ist(view.ends_at)} with {units} seat(s) free.")
            else:
                lo, hi = _day(item.starts_at) - timedelta(days=2), _day(item.starts_at) + timedelta(days=2)
                reasons.append(f"No {BY_CODE[origin].name} to {city} flight from "
                               f"{day_label(lo)} to {day_label(hi)} has {units} seat(s) free.")
            for d in sorted(found, key=lambda d: abs((d - _day(item.starts_at)).days))[:1]:
                could.append(f"Fly on {day_label(d)} instead: {found[d]} flight(s) have "
                             f"{units} seat(s) free (search_flights)")
            from receipts.domain.search import _hub_suggestions
            could += _hub_suggestions(p, BY_CODE[origin], BY_CODE[dest])[:1]
            if units > 1:
                could.append("Travel with fewer passengers on this booking")
    elif item.kind == "stay":
        nights = len(inv)
        ci = _day(item.starts_at)
        co = ci + timedelta(days=nights)
        product = inv[0].product_code
        rooms = units
        new_ci = None
        if is_root:  # the hotel itself can't honour it: same dates, another hotel
            new_ci, new_co, same_ok = ci, co, False
        elif root.state == "broken":
            waiting = (f"Repair {root_label} first. If the replacement lands on the "
                       "check-in day or the day before, or after midnight by 06:00 IST the "
                       "next morning (a late check-in), this stay needs nothing. Call "
                       "find_repairs again after that repair.")
        else:
            arr = _arrival_into(views, root, item.city_code)
            if arr is None:
                reasons.append(f"Nothing on this trip gets to {city} now, so no stay change "
                               "fixes it.")
                could.append(f"Book a flight to {city} landing by {day_label(ci)}, then call "
                             "find_repairs again")
            else:
                new_ci = first_night(arr.ends_at)  # landing by 06:00 needs the night before
                new_co = co if co > new_ci else new_ci + timedelta(days=nights)
                same_ok = True
        if new_ci is not None:
            if _in_window(new_ci, now) and new_ci < new_co <= horizon_end(now):
                offers = p.stays(item.city_code, new_ci, new_co, rooms, None, None,
                                 held_by_trip=item.trip_id)  # D53: its own rooms count
                offers = [o for o in offers if same_ok or o.product_code != product]
                add(offers, lambda o: (o.product_code != product,))
            if not cands:
                reasons.append(f"No hotel in {city} has {rooms} room(s) free from "
                               f"{day_label(new_ci)} to {day_label(new_co)}.")
                could += ["Move the dates by a day (search_stays)",
                          "Split the stay across two hotels"]
    else:  # activity
        day = _day(item.starts_at)
        product = inv[0].product_code
        earliest = None
        if is_root:  # the operator closed it: another activity or slot
            earliest, same_ok = now, False
        elif root.state == "broken":
            waiting = (f"Repair {root_label} first; this activity may need nothing "
                       "afterwards. Call find_repairs again after that repair.")
        else:
            arr = _arrival_into(views, root, item.city_code)
            if arr is None and root.item.kind == "flight":
                reasons.append(f"Nothing on this trip gets to {BY_CODE[item.city_code].name} "
                               "in time now, so no activity change fixes it.")
                could.append("Book a flight there first, then call find_repairs again")
            else:
                earliest = max(now, arr.ends_at + timedelta(hours=1)) if arr else now
                same_ok = True
        if earliest is not None:
            for k in (0, 1):
                d = day + timedelta(days=k)
                if not _in_window(d, now):
                    continue
                offers = [o for o in p.activities(item.city_code, d, units, earliest, None, None)
                          if same_ok or not (o.product_code == product and k == 0)]
                add(offers, lambda o: (o.product_code != product,
                                       abs((o.starts_at - item.starts_at).total_seconds())))
            if not cands:
                reasons.append(f"No activity in {city} on {day_label(day)} or the next day has "
                               f"{units} spot(s) free after {ist(earliest)}.")
                could += ["Pick another day (search_activities)", "Go with fewer participants"]

    fit, over = _pick(cands)
    if fit:
        over = []  # over-budget options are listed only when nothing fits (D36)
    shown = fit + over
    quotes = quote_mod.issue(session, [c.offer for c in shown],
                             {"search": "repairs", "disruption": a.disruption.id}, now) if shown else []
    opts = [_option(c.offer, q, refund, tot) for c, q in zip(shown, quotes)]
    for i, o in enumerate(opts, start=1):
        o["option"] = i
    if item.kind == "flight":  # D44: say so when an option means a late check-in
        stays = [views[i] for i in a.watch_ids if views[i].item.kind == "stay"
                 and views[i].state == "live" and views[i].item.city_code == item.city_code]
        for c, o in zip(shown, opts):
            late = [v for v in stays if is_late_arrival(c.offer.ends_at, v.starts_at)]
            if late:
                o["note"] = (f"Lands {ist(c.offer.ends_at)}, after midnight: the room at "
                             f"{late[0].item.label} for the night of "
                             f"{day_label(_day(late[0].starts_at))} is still needed and is kept. "
                             "It means a late check-in; the stay needs no change.")
    options, over_opts = opts[:len(fit)], opts[len(fit):]

    step: dict[str, Any] = {
        "item_id": item.id,
        "_starts": view.starts_at,
        "booking_id": b.id,
        "kind": item.kind,
        "what": item.label,
        "when": f"{ist(view.starts_at)} to {ist(view.ends_at)}",
        "why": why,
        "disruption_id": a.disruption.id,
        "refund_if_changed_or_cancelled": inr(refund),
        "refund_basis": basis["text"],
    }
    if role == "delayed":
        step["status"] = "optional"
        step["note"] = ("The flight still flies, later. Changing to an earlier flight would also "
                        "fix the items below; or repair those items instead.")
    elif waiting:
        step["status"] = "waiting"
        step["note"] = waiting
    else:
        step["status"] = "needs repair"
    if not waiting:
        step["repairable"] = bool(options)
        step["options"] = options
        if not options:
            if over_opts:
                cheapest = min(over, key=lambda c: c.price)
                short = tot.net_paise - refund + cheapest.price - tot.budget_paise
                reasons.append(f"The cheapest replacement ({inr(cheapest.price)}) would take the "
                               f"trip {inr(short)} over budget.")
                could.insert(0, f"Raise the budget by {inr(short)}, or book an option from "
                                "options_over_budget anyway (allowed, with a budget warning)")
                step["options_over_budget"] = over_opts
            step["reasons"] = reasons
            step["what_could_change"] = could[:4]
        step["next_call"] = (f"preview_change(trip_id='{trip.id}', booking_id='{b.id}', "
                             "action='change', new_quote_id=<quote_id of the chosen option>)")
    step["cancel_option"] = {
        "refund_back": inr(refund),
        "trip_total_after": inr(tot.net_paise - refund),
        "call": f"preview_change(trip_id='{trip.id}', booking_id='{b.id}', action='cancel')",
    }
    return step


def _open_summary(views: dict[str, View], assessments: list[Assessment]) -> list[dict[str, Any]]:
    out = []
    for a in assessments:
        d = a.disruption
        entry: dict[str, Any] = {
            "disruption_id": d.id,
            "kind": d.kind,
            "what": a.root.item.label,
            "status": "needs repair" if a.needs_action else "no action needed",
            "at_risk": [{"item_id": r.item_id, "what": views[r.item_id].item.label,
                         "reason": r.reason} for r in a.at_risk],
        }
        if d.kind == "flight_delayed":
            entry["delay"] = (f"{_hours(d.details['delay_minutes'])}: now departs "
                              f"{ist(datetime.fromisoformat(d.details['new']['starts_at']))}, "
                              f"lands {ist(datetime.fromisoformat(d.details['new']['ends_at']))}")
        if a.notes:
            entry["notes"] = list(a.notes)
        if a.root_state == "resolved":
            entry["note"] = ("The disrupted booking itself has been changed or cancelled; "
                             "what is left is listed under at_risk.")
        out.append(entry)
    return out


def open_disruptions(session: Session, trip_id: str) -> list[dict[str, Any]]:
    views, drs = _load(session, trip_id)
    return _open_summary(views, _assess(views, drs))


def delay_notes(session: Session, trip_id: str) -> dict[str, str]:
    views, _ = _load(session, trip_id)
    return {v.item.id: (f"Delayed by {_hours(v.delay['minutes'])} ({v.delay['disruption_id']}): "
                        f"now departs {ist(v.starts_at)}, lands {ist(v.ends_at)}")
            for v in views.values() if v.delay and v.item.booking_id}


def _recommend(steps: list[dict[str, Any]], tot: Totals) -> dict[str, Any] | None:
    """D55: one coordinated recommendation across all steps (flight, then stays, then
    activities and transfers): for each step the first-ranked option that still keeps the
    WHOLE trip within budget, else that step's cheapest option, flagged. Read-only advice:
    each step is still previewed and approved on its own."""
    picks, running, over = [], tot.net_paise, False
    for s in steps:
        opts = [o for o in s.get("options") or [] if "net_paise" in o]
        if not opts:
            picks.append({"step": s["step"], "what": s["what"],
                          "choose": "no option available: see the step's reasons"})
            continue
        fit = next((o for o in opts if running + o["net_paise"] <= tot.budget_paise), None)
        o = fit or min(opts, key=lambda x: x["net_paise"])
        over = over or fit is None
        running += o["net_paise"]
        picks.append({"step": s["step"], "what": s["what"], "choose": o["what"],
                      "quote_id": o["quote_id"], "net_cost": o["net_cost"]})
    if not picks:
        return None
    return {
        "steps": picks,
        "trip_total_after": inr(running),
        "remaining_budget_after": inr(tot.budget_paise - running),
        "fits_budget": running <= tot.budget_paise,
        "note": ("Apply one step at a time (preview_change, the user's yes, then change_booking "
                 "or cancel_booking) and call find_repairs again after each: later options can "
                 "change once earlier repairs are made."
                 + (" No combination fits the budget; the cheapest options are shown."
                    if over else "")),
    }


def find_repairs(session: Session, trip_id: str, now: datetime) -> dict[str, Any]:
    trip = trips.get(session, trip_id)
    views, drs = _load(session, trip.id)
    assessments = _assess(views, drs)
    tot = totals(session, trip.id)
    tail = {
        "changed": ("Nothing: find_repairs only lists options and quotes them. It never closes "
                    "or accepts a disruption; only an approved change or cancel does."),
        "trip_total": inr(tot.net_paise),
        "remaining_budget": inr(tot.remaining_paise),
    }
    if not assessments:
        return {"ok": True, "source": "sample data", "trip_id": trip.id,
                "message": "Nothing on this trip is disrupted, so there is nothing to repair.",
                "open_disruptions": [], "repairs": [],
                "next_step": "Tell the user nothing needs repairing.", **tail}

    held = _held_inventory(session, trip.id)
    steps: list[dict[str, Any]] = []
    done: set[str] = set()
    for a in assessments:
        targets: list[tuple[View, str, str]] = []
        if a.root_state == "broken":
            targets.append((a.root, "root", f"{KIND_TEXT[a.disruption.kind].capitalize()} "
                                            f"(simulated, {a.disruption.id})."))
        elif a.root_state == "delayed" and a.at_risk:
            targets.append((a.root, "delayed",
                            f"Delayed by {_hours(a.disruption.details['delay_minutes'])} "
                            f"(simulated, {a.disruption.id}); now lands {ist(a.root.ends_at)}."))
        for r in a.at_risk:
            targets.append((views[r.item_id], "knock_on", r.reason))
        for view, role, why in targets:
            if view.item.id in done:
                continue
            done.add(view.item.id)
            steps.append(_step(session, trip=trip, a=a, view=view, role=role, why=why,
                               views=views, assessments=assessments, held=held, tot=tot,
                               now=now))
    # The promised order across every open disruption: the disrupted flight first, then
    # stays, then activities, each by start time. A stay always comes before the activities
    # that depend on it.
    rank = {"flight": 0, "stay": 1, "activity": 2}
    steps.sort(key=lambda s: (rank.get(s["kind"], 0), s["_starts"]))
    for i, s in enumerate(steps, start=1):
        del s["_starts"]
        s["step"] = i
    quote_mod.purge_expired(session, now)

    stuck = [s for s in steps if s.get("repairable") is False]
    plan = _recommend(steps, tot)
    out: dict[str, Any] = {
        "ok": True,
        "source": "sample data",
        "trip_id": trip.id,
        "message": (f"{len(steps)} item(s) to look at, in repair order." if steps else
                    "The open disruptions need no action now: nothing is at risk."),
        "open_disruptions": _open_summary(views, assessments),
        "repairs": steps,
    }
    if plan:
        out["recommended_plan"] = plan
    if stuck:
        out["not_repairable"] = [f"Step {s['step']} ({s['what']}): " + " ".join(s["reasons"])
                                 for s in stuck]
    out["demo_only"] = DEMO_ONLY
    out["next_step"] = (
        "These options are real sample-data inventory, quoted for 15 minutes. Show the user the "
        "steps in order, with each option's price, refund_back, net_cost and fits_budget, and "
        "ask which to apply. For the chosen option call preview_change (the next_call), show "
        "the preview, and only after a clear yes call change_booking or cancel_booking. Call "
        "find_repairs again after each repair. If repairable is false, tell the user why "
        "(reasons) and what they could change. Never suggest an option that isn't listed here."
        if steps else
        "Tell the user the disruption needs no action: nothing on the trip is at risk. It stays "
        "open until a repair is approved, and it blocks nothing.")
    notes = [n for a in assessments for n in a.notes]
    if notes:
        out["notes"] = notes
        out["next_step"] += (" Also tell the user each note in notes (for example a late "
                             "check-in); notes need no change and offer nothing to book.")
    out.update(tail)
    return out
