"""compare_modes_route (D58): flight, train, bus and cab on one route and date, in one table.

Read-only apart from quotes: it runs the same searches as search_flights, search_trains,
search_buses and search_cabs (same quotes, terms and rules) and picks per mode:
flight cheapest and fastest, train cheapest class and fastest train, bus cheapest,
intercity cab cheapest. Door-to-door time adds DOOR_EXTRA_HOURS (flights 2.5 h for airports,
as destination_info does). It never recommends an option the searches did not return.

Not to be confused with compare_options, which ranks 2 to 5 quotes of ONE kind.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from receipts.domain import routes, search
from receipts.domain.cities import resolve_city
from receipts.domain.formatting import check_count, day_label, inr, parse_day
from receipts.domain.ground import DOOR_EXTRA_HOURS, why_not
from receipts.errors import DomainError

BASIS = ("Door to door adds 2.5 h for flights (to, through and from airports), 1 h for "
         "trains, 45 min for buses (stations); cabs pick up at the door. Best balance: the "
         "lowest sum of price relative to the cheapest and door-to-door time relative to the "
         "fastest. Sample data.")
MODE = {"flight": "Flight", "train": "Train", "bus": "Bus", "cab": "Cab"}


def _minutes(text: str | None) -> int:
    """'23h 05m' or '45m' (search._duration) -> minutes."""
    total = 0
    for part in (text or "").split():
        if part.endswith("h"):
            total += int(part[:-1]) * 60
        elif part.endswith("m"):
            total += int(part[:-1])
    return total


def _hours(minutes: float) -> str:
    h, m = divmod(int(round(minutes)), 60)
    return f"{h}h {m:02d}m" if h else f"{m}m"


def _paise(r: dict[str, Any]) -> int:
    return int(round(float(r["quoted_price_inr"]) * 100))


def _row(mode: str, pick: str, r: dict[str, Any], name: str, pax: int,
         depart: str, arrive: str) -> dict[str, Any]:
    travel = _minutes(r.get("duration"))
    door = travel + DOOR_EXTRA_HOURS[mode] * 60
    total = _paise(r)
    return {
        "mode": f"{MODE[mode]} ({pick})" if pick else MODE[mode],
        "kind": mode,
        "name": name,
        "depart": r.get(depart),
        "arrive": r.get(arrive),
        "travel_time": _hours(travel),
        "door_to_door": _hours(door),
        "total": inr(total),
        "per_person": inr(total // pax),
        "quote_id": r["quote_id"],
        "free_cancellation_until": r.get("free_cancellation_until"),
        "_total": total, "_door": door,
    }


def _pick(rows: list[dict[str, Any]], key: Any) -> dict[str, Any]:
    return min(rows, key=lambda r: (key(r), r["_total"], r["_door"]))


def compare_route(session: Session, *, origin: str, destination: str, date: str,
                  passengers: int, now: datetime) -> dict[str, Any]:
    o = resolve_city(origin, "origin city")
    d = resolve_city(destination, "destination city")
    if o.code == d.code:
        raise DomainError(f"The origin and destination are both {o.name}.",
                          ["Ask the user where they are going",
                           f"For a ride within {o.name}, use search_cabs with kind='local_ride'"])
    day = parse_day(date, "travel date", now)
    pax = check_count(passengers, "passengers", 1, 9)
    common = dict(origin=o.code, destination=d.code, date=day.isoformat(), passengers=pax,
                  sort_by="price", limit=20, now=now)
    rows: list[dict[str, Any]] = []
    missing: list[str] = []

    if routes.has_route(o.code, d.code):
        fl = search.search_flights(session, max_price_rupees=None, **common).get("results") or []
        if fl:
            cheap = fl[0]
            fast = min(fl, key=lambda r: (_minutes(r["duration"]), _paise(r)))
            for pick, r in (("cheapest", cheap), ("fastest", fast)):
                if pick == "fastest" and r is cheap:
                    rows[-1]["mode"] = "Flight (cheapest, fastest)"
                    continue
                rows.append(_row("flight", pick, r, r["flight"], pax, "departs", "arrives"))
        else:
            missing.append(f"Flight: no seats for {pax} that day")
    else:
        missing.append("Flight: no direct flight in the sample data")

    reason = why_not("train", o, d)
    if reason is None:
        tr = search.search_trains(session, travel_class=None, max_price_rupees=None,
                                  **common).get("results") or []
        if tr:
            cheap = tr[0]
            fast = min(tr, key=lambda r: (_minutes(r["duration"]), _paise(r)))
            for pick, r in (("cheapest class", cheap), ("fastest", fast)):
                if pick == "fastest" and r is cheap:
                    rows[-1]["mode"] = "Train (cheapest, fastest)"
                    continue
                rows.append(_row("train", pick, r, f"{r['train']}, {r['class']}", pax,
                                 "departs", "arrives"))
        else:
            missing.append(f"Train: no seats for {pax} that day")
    else:
        missing.append(f"Train: {reason}")

    reason = why_not("bus", o, d)
    if reason is None:
        bs = search.search_buses(session, max_price_rupees=None, **common).get("results") or []
        if bs:
            rows.append(_row("bus", "cheapest", bs[0], bs[0]["bus"], pax, "departs", "arrives"))
        else:
            missing.append(f"Bus: no seats for {pax} that day")
    else:
        missing.append(f"Bus: {reason}")

    reason = why_not("cab", o, d)
    if reason is None:
        cb = search.search_cabs(session, city=None, kind="intercity", hours=None,
                                **{**common, "limit": 20}).get("results") or []
        if cb:
            r = cb[0]
            rows.append(_row("cab", "cheapest", r, f"{r['vehicle']} × {r['cars']}", pax,
                             "pickup", "drop_off"))
        else:
            missing.append(f"Cab: none free for {pax} that day")
    else:
        missing.append(f"Cab: {reason}")

    query = {"origin": f"{o.name} ({o.code})", "destination": f"{d.name} ({d.code})",
             "date": day_label(day), "passengers": pax}
    if not rows:
        return {"ok": True, "source": "sample data", "query": query, "count": 0,
                "options": [], "not_available": missing,
                "message": f"Nothing from {o.name} to {d.name} on {day_label(day)} in the "
                           "sample data.",
                "alternatives": ["Try another date", "Try a nearby city"],
                "summary": "\n".join([f"Nothing from {o.name} to {d.name} on "
                                      f"{day_label(day)} (sample data)."]
                                     + [f"- {m}" for m in missing])}

    min_total = min(r["_total"] for r in rows)
    min_door = min(r["_door"] for r in rows)
    cheapest = _pick(rows, lambda r: r["_total"])
    fastest = _pick(rows, lambda r: r["_door"])
    balance = _pick(rows, lambda r: r["_total"] / min_total + r["_door"] / max(min_door, 1))

    def others(best: dict[str, Any], key: str) -> list[dict[str, Any]]:
        return sorted((r for r in rows if r is not best and r["kind"] != best["kind"]),
                      key=lambda r: r[key])

    nxt = others(cheapest, "_total")
    why_cheap = (f"{cheapest['total']} for {pax} ({cheapest['per_person']} each)"
                 + (f", {inr(nxt[0]['_total'] - cheapest['_total'])} less than the cheapest "
                    f"{nxt[0]['kind']}" if nxt else ""))
    nxt = others(fastest, "_door")
    why_fast = (f"{fastest['door_to_door']} door to door"
                + (f", {_hours(nxt[0]['_door'] - fastest['_door'])} quicker than the fastest "
                   f"{nxt[0]['kind']}" if nxt else ""))
    why_balance = (f"{balance['total']} ({balance['_total'] / min_total:.1f}× the cheapest) and "
                   f"{balance['door_to_door']} door to door "
                   f"({balance['_door'] / max(min_door, 1):.1f}× the fastest): the lowest "
                   "combined score")
    verdict = {
        "cheapest": {"option": f"{cheapest['mode']}: {cheapest['name']}", "why": why_cheap,
                     "quote_id": cheapest["quote_id"]},
        "fastest_door_to_door": {"option": f"{fastest['mode']}: {fastest['name']}",
                                 "why": why_fast, "quote_id": fastest["quote_id"]},
        "best_balance": {"option": f"{balance['mode']}: {balance['name']}", "why": why_balance,
                         "quote_id": balance["quote_id"]},
    }
    head = (f"| Mode | Option | Departs | Arrives | Travel time | Door to door | "
            f"Total ({pax}) | Per person |")
    table = "\n".join([head, "|" + "---|" * 8] + [
        f"| {r['mode']} | {r['name']} | {r['depart']} | {r['arrive']} | {r['travel_time']} | "
        f"{r['door_to_door']} | {r['total']} | {r['per_person']} |" for r in rows])
    lines = [f"Cheapest = {verdict['cheapest']['option']} — {why_cheap}",
             f"Fastest door-to-door = {verdict['fastest_door_to_door']['option']} — {why_fast}",
             f"Best balance = {verdict['best_balance']['option']} — {why_balance}"]
    options = [{k: v for k, v in r.items() if not k.startswith("_")} for r in rows]
    return {
        "ok": True,
        "source": "sample data",
        "query": query,
        "count": len(options),
        "options": options,
        **verdict,
        **({"not_available": missing} if missing else {}),
        "basis": BASIS,
        "table": table,
        "verdict_lines": lines,
        "summary": "\n".join([f"**{o.name} → {d.name}, {day_label(day)}, {pax} traveller(s)** "
                              "(sample data)", table, *lines]
                             + [f"- Not available: {m}" for m in missing]),
        "next_step": ("Show the summary as it is. Each option has a quote_id that holds its "
                      "price for 15 minutes; to book one call book_item(trip_id, quote_id), or "
                      "book_trip for several. Nothing is booked."),
    }
