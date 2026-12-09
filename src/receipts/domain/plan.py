"""plan_trip (D52): one call instead of four to six. All of it is sample data.

Runs the outbound and return flight searches, a stay search and an activity search in one
transaction, through the same search functions the single tools use (same quotes, terms
and rules), then puts together up to three packages: cheapest, best value and comfort.
It writes only quotes; nothing is booked.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from receipts.domain import search
from receipts.domain.formatting import check_choice, check_count, check_price, inr, parse_day
from receipts.errors import DomainError

STYLES = ("balanced", "budget", "comfort")


def _local(text: str | None) -> datetime | None:
    """'20 May 2027, 12:25 BST' -> naive local datetime (same city on both sides)."""
    try:
        return datetime.strptime(" ".join((text or "").split(" ")[:4]), "%d %b %Y, %H:%M")
    except ValueError:
        return None


def _transfers(session: Session, city: str, flight: dict[str, Any] | None, pax: int,
               now: datetime, arriving: bool) -> tuple[dict[str, Any] | None,
                                                       dict[str, Any] | None,
                                                       dict[str, Any] | None]:
    """The first shared shuttle and the first private car that fit a flight: after it lands
    (arriving), or 2.5 to 4 hours before it departs. Returns (search part, shuttle, car)."""
    if not flight:
        return None, None, None
    at = _local(flight.get("arrives") if arriving else flight.get("departs"))
    if at is None:
        return None, None, None
    start = at + timedelta(minutes=30) if arriving else at - timedelta(hours=4)
    latest = at + timedelta(hours=3) if arriving else at - timedelta(minutes=150)
    found = search.search_activities(
        session, city=city, date=start.date().isoformat(), participants=pax,
        category="transfer", max_price_rupees=None, sort_by="time", limit=20, now=now,
        direction="to_city" if arriving else "to_airport", after=start.strftime("%H:%M"))
    fits = [r for r in found.get("results") or []
            if (t := _local(r.get("starts"))) is not None and start <= t <= latest]
    shuttle = next((r for r in fits if "shuttle" in r["activity"]), None)
    car = next((r for r in fits if "per car" in r["activity"]), None)
    keep = [r for r in (shuttle, car) if r]
    return {"count": len(keep), "results": keep}, shuttle, car


def _part(out: dict[str, Any]) -> dict[str, Any]:
    keep = ("count", "results", "message", "alternatives")
    return {k: out[k] for k in keep if k in out}


def _price(r: dict[str, Any] | None) -> int:
    return int(round(float(r["quoted_price_inr"]) * 100)) if r else 0


def _package(name: str, why: str, picks: list[tuple[str, dict[str, Any] | None]],
             budget_paise: int | None) -> dict[str, Any] | None:
    chosen = [(k, r) for k, r in picks if r]
    if not chosen:
        return None
    total = sum(_price(r) for _, r in chosen)
    from receipts.domain import fx

    pkg: dict[str, Any] = {
        "package": name, "why": why, "total": inr(total), "total_inr": total // 100,
        "indicative": fx.text(total),
        "items": [{"kind": k, "what": r.get("flight") or r.get("hotel") or r.get("activity"),
                   "quote_id": r["quote_id"], "price": r.get("quoted_price")}
                  for k, r in chosen],
        "quote_ids": [r["quote_id"] for _, r in chosen],  # for book_trip, as given
    }
    if budget_paise is not None:
        pkg["fits_budget"] = total <= budget_paise
        pkg["budget_left_after"] = inr(budget_paise - total)
    return pkg


def plan(session: Session, *, origin: str, destination: str, depart: str,
         return_date: str | None, travellers: int, nights: int | None,
         budget_rupees: float | None, style: str, now: datetime,
         include_transfers: bool = True, include_ground: bool = False) -> dict[str, Any]:
    pax = check_count(travellers, "travellers", 1, 8)
    sty = check_choice(style or "balanced", "style", STYLES)
    budget = check_price(budget_rupees, "budget")
    out_day = parse_day(depart, "departure date", now)
    ret_day: date | None = parse_day(return_date, "return date", now) if return_date else None
    if ret_day is not None and ret_day <= out_day:
        raise DomainError(
            f"The return date must be after the departure date ({out_day:%d %b %Y}).",
            ["Ask the user for the return date", "Leave return_date out for a one-way plan"])
    n = (ret_day - out_day).days if ret_day else check_count(nights or 3, "nights", 1, 30)
    if n > 30:
        raise DomainError("Plans can cover at most 30 nights.", ["Shorten the trip"])

    common = dict(passengers=pax, max_price_rupees=None, sort_by="price", limit=3, now=now)
    outbound = search.search_flights(session, origin=origin, destination=destination,
                                     date=out_day.isoformat(), **common)
    back = (search.search_flights(session, origin=destination, destination=origin,
                                  date=ret_day.isoformat(), **common) if ret_day else None)
    check_out = out_day + timedelta(days=n)
    stays = search.search_stays(
        session, city=destination, check_in=out_day.isoformat(), check_out=check_out.isoformat(),
        guests=pax, max_price_per_night_rupees=None, min_rating=None,
        sort_by="rating" if sty == "comfort" else "price", limit=5, now=now)
    act_day = out_day + timedelta(days=1) if n >= 1 else out_day
    acts = search.search_activities(
        session, city=destination, date=act_day.isoformat(), participants=pax, category=None,
        max_price_rupees=None, sort_by="rating", limit=3, now=now)

    fo = (outbound.get("results") or [None])[0]
    fr = (back.get("results") or [None])[0] if back else None
    st = stays.get("results") or []
    cheapest = min(st, key=_price, default=None)
    comfort = max(st, key=lambda r: (r.get("rating") or 0, -_price(r)), default=None)
    value = max(st, key=lambda r: (r.get("rating") or 0) / max(_price(r), 1) ** 0.5, default=None)
    top_act = (acts.get("results") or [None])[0]
    t_in = t_out = None
    sh_in = car_in = sh_out = car_out = None
    if include_transfers:
        t_in, sh_in, car_in = _transfers(session, destination, fo, pax, now, arriving=True)
        if fr:
            t_out, sh_out, car_out = _transfers(session, destination, fr, pax, now,
                                                arriving=False)

    packages = [p for p in (
        _package("cheapest", "lowest total", [("flight", fo), ("flight", fr), ("stay", cheapest)],
                 budget),
        _package("best value", "best rating for the price, shared airport shuttles",
                 [("flight", fo), ("flight", fr), ("stay", value), ("activity", top_act),
                  ("transfer", sh_in), ("transfer", sh_out)], budget),
        _package("comfort", "highest-rated stay, top activity, private airport cars",
                 [("flight", fo), ("flight", fr), ("stay", comfort), ("activity", top_act),
                  ("transfer", car_in or sh_in), ("transfer", car_out or sh_out)], budget),
    ) if p]
    seen: set[tuple[str, ...]] = set()
    unique = []
    for p in packages:
        key = tuple(i["quote_id"] for i in p["items"])
        if key not in seen:
            seen.add(key)
            unique.append(p)

    ground = None
    if include_ground:  # D58: flight vs train vs bus vs cab, the same as compare_modes_route
        from receipts.domain import modes

        ground = modes.compare_route(session, origin=origin, destination=destination,
                                     date=out_day.isoformat(), passengers=pax, now=now)
    q = outbound["query"]
    result: dict[str, Any] = {
        "ok": True, "source": "sample data",
        "query": {"from": q["origin"], "to": q["destination"], "depart": q["date"],
                  **({"return": back["query"]["date"]} if back else {}), "nights": n,
                  "travellers": pax, "style": sty,
                  **({"budget": inr(budget)} if budget is not None else {})},
        "outbound_flights": _part(outbound),
        **({"return_flights": _part(back)} if back else {}),
        "stays": _part(stays),
        "activities": _part(acts),
        **({"arrival_transfers": t_in} if t_in else {}),
        **({"departure_transfers": t_out} if t_out else {}),
        **({"getting_there": ground} if ground else {}),
        "packages": unique,
        "next_step": ("Show the summary and ask which package the user wants. Nothing is "
                      "booked: book the chosen package with book_trip(trip_id, quote_ids) "
                      "(one combined preview, one yes). Quotes hold their price for 15 "
                      "minutes. No trip yet? create_trip first."),
    }
    return result
