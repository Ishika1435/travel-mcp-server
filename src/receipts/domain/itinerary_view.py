"""get_itinerary (D55): the trip day by day, in each place's local time. Read-only.

Built from the same rows as get_trip_summary (trip items and their bookings). A flight is
listed on its local departure day; a stay on each night it covers. Gaps are pointed out:
nights between arriving and leaving with no stay booked.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from receipts.domain import trips
from receipts.domain.itinerary import MOVES
from receipts.domain.cities import BY_CODE
from receipts.domain.formatting import day_label, inr, local_day, local_time
from receipts.models import Booking, TripItem

ICON = {"flight": "✈", "stay": "🏨", "activity": "📍", "train": "🚆", "bus": "🚌", "cab": "🚕"}


def _tz(code: str | None) -> str:
    c = BY_CODE.get(code or "")
    return c.tz if c else "Asia/Kolkata"


def itinerary(session: Session, trip_id: str) -> dict[str, Any]:
    t = trips.get(session, trip_id)
    rows = session.execute(
        select(TripItem, Booking).join(Booking, Booking.id == TripItem.booking_id, isouter=True)
        .where(TripItem.trip_id == t.id, TripItem.status != "cancelled")
        .order_by(TripItem.starts_at)).all()
    origins = trips._flight_origins(session, [b.id for i, b in rows if b and i.kind in MOVES])
    days: dict[date, list[dict[str, Any]]] = {}
    nights: set[date] = set()
    first_arrival: date | None = None
    last_departure: date | None = None

    def add(d: date, entry: dict[str, Any]) -> None:
        days.setdefault(d, []).append(entry)

    for item, b in rows:
        city = BY_CODE.get(item.city_code)
        base = {"kind": item.kind, "what": item.label, "status": item.status,
                "booking_id": b.id if b else None, "price": inr(b.total_paise) if b else None}
        if item.kind == "flight" or (item.kind in MOVES and b is not None
                                     and origins.get(b.id)):  # D58: + trains, buses, cabs
            o_tz, d_tz = _tz(origins.get(b.id) if b else None), _tz(item.city_code)
            dep_day = local_day(item.starts_at, o_tz)
            verb = "lands" if item.kind == "flight" else "arrives"
            add(dep_day, {**base, "_at": item.starts_at, "time": local_time(item.starts_at, o_tz),
                          "note": f"{verb} {local_time(item.ends_at, d_tz)}"
                                  + (f" on {day_label(local_day(item.ends_at, d_tz))}"
                                     if local_day(item.ends_at, d_tz) != dep_day else "")})
            arr = local_day(item.ends_at, d_tz)
            first_arrival = arr if first_arrival is None else min(first_arrival, arr)
            last_departure = dep_day if last_departure is None else max(last_departure, dep_day)
        elif item.kind == "stay":
            tz = _tz(item.city_code)
            ci, co = local_day(item.starts_at, tz), local_day(item.ends_at, tz)
            add(ci, {**base, "_at": item.starts_at, "time": f"check-in from {local_time(item.starts_at, tz)}",
                     "note": f"until {day_label(co)}"})
            add(co, {**base, "_at": item.ends_at, "time": f"check-out by {local_time(item.ends_at, tz)}",
                     "note": city.name if city else ""})
            d = ci
            while d < co:
                nights.add(d)
                d += timedelta(days=1)
        else:
            tz = _tz(item.city_code)
            add(local_day(item.starts_at, tz),
                {**base, "_at": item.starts_at, "time": local_time(item.starts_at, tz),
                 "note": f"until {local_time(item.ends_at, tz)}"})

    gaps = []
    if first_arrival and last_departure and last_departure > first_arrival:
        d = first_arrival
        while d < last_departure:
            if d not in nights:
                gaps.append(day_label(d))
            d += timedelta(days=1)
    out_days = [{"date": day_label(d),
                 "items": [{k: x for k, x in e.items() if k != "_at"}
                           for e in sorted(v, key=lambda e: e["_at"])]}
                for d, v in sorted(days.items())]
    lines = [f"**Itinerary** · {len(out_days)} day(s) · sample data"]
    for day in out_days:
        lines.append(f"**{day['date']}**")
        for e in day["items"]:
            flag = "" if e["status"] in ("booked", "repaired") else f" ({e['status']})"
            lines.append(f"- {ICON.get(e['kind'], '•')} {e['time']} · {e['what']}"
                         + (f" · {e['note']}" if e.get("note") else "") + flag)
    if gaps:
        lines.append("⚠ No stay booked for the night(s) of " + ", ".join(gaps) + ".")
    if not out_days:
        lines.append("Nothing booked yet.")
    return {"ok": True, "source": "sample data", "trip_id": t.id, "days": out_days,
            "nights_without_a_stay": gaps, "summary": "\n".join(lines)}
