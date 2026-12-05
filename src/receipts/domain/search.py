"""Search orchestration: validate input, ask the provider, issue quotes, explain results.

Every function takes `now` so tests control the clock. Results are plain dicts ready to
return from a tool. Problems with the input raise DomainError (ok: false); a valid search
with nothing available returns ok: true, count: 0 with alternatives (D19).
"""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from receipts.config import WINDOW_END
from receipts.domain import quotes as quote_mod
from receipts.domain.cities import BY_CODE, CITIES, CityInfo, resolve_city
from receipts.domain.formatting import (
    check_choice, check_count, check_limit, check_price, day_label, inr, ist, ist_time,
    parse_day, rupees, window_text,
)
from receipts.domain.policy import compact_terms
from receipts.domain.inventory import InventoryProvider, Offer, SyntheticProvider
from receipts.errors import DomainError

SOURCE = "sample data"
NEXT_STEP = (
    "Show the user the options with their price and cancellation terms "
    "(free_cancellation_until, refund_if_cancelled_now). To book one, call "
    "book_item(trip_id, quote_id) within 15 minutes, while the quote holds its price: it "
    "returns the details and terms with a confirmation_id and books nothing until you call "
    "it again with the confirmation_id after the user says yes. No trip yet? Call create_trip "
    "first."
)
CANCELLATION_NOTE = (
    "free_cancellation_until and refund_if_cancelled_now assume the option is booked now: "
    "full refund within 60 minutes of booking (the regret window) or 48 hours or more before "
    "it starts; 50% within 48 hours; nothing once started. The regret window is once per item "
    "per trip and at most 3 per trip, so book_item's confirmation step gives the exact terms "
    "for the trip."
)
ACTIVITY_CATEGORIES = ("food", "heritage", "culture", "nature", "adventure")


def _duration(minutes: int) -> str:
    h, m = divmod(int(minutes), 60)
    return f"{h}h {m:02d}m" if h else f"{m}m"


def _left(n: int, noun: str) -> str:
    """'only 1 seat left', 'only 3 seats left', '40 seats left'."""
    word = noun if n != 1 else noun[:-1]
    return f"only {n} {word} left" if n <= 3 else f"{n} {word} left"


def _quote_fields(q) -> dict[str, Any]:
    return {
        "quote_id": q.id,
        "quoted_price_inr": rupees(q.price_paise),
        "quoted_price": inr(q.price_paise),
        "quote_expires_at": ist(q.expires_at),
    }


def _envelope(kind: str, query: dict[str, Any], results: list[dict[str, Any]],
              message: str | None = None, alternatives: list[str] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": True,
        "source": SOURCE,
        "kind": kind,
        "query": query,
        "count": len(results),
        "results": results,
    }
    if results:
        out["cancellation_note"] = CANCELLATION_NOTE
        out["next_step"] = NEXT_STEP
    else:
        out["message"] = message or "No options matched."
        out["alternatives"] = alternatives or []
    return out


# --- flights ---------------------------------------------------------------


def _hub_suggestions(p: InventoryProvider, o: CityInfo, d: CityInfo) -> list[str]:
    hubs = [h for h in CITIES if h.code not in (o.code, d.code)
            and p.has_route(o.code, h.code) and p.has_route(h.code, d.code)]
    return [f"Fly {o.name} to {h.name}, then {h.name} to {d.name} (two searches)" for h in hubs[:2]]


def search_flights(session: Session, *, origin: str, destination: str, date: str,
                   passengers: int, max_price_rupees: float | None, sort_by: str,
                   limit: int, now: datetime) -> dict[str, Any]:
    o = resolve_city(origin, "origin city")
    d = resolve_city(destination, "destination city")
    if o.code == d.code:
        raise DomainError(
            f"The origin and destination are both {o.name}.",
            ["Ask the user where they are flying to",
             f"Use search_stays or search_activities for plans inside {o.name}"],
        )
    day = parse_day(date, "travel date", now)
    pax = check_count(passengers, "passengers", 1, 9)
    max_paise = check_price(max_price_rupees, "max price per person")
    sort = check_choice(sort_by, "sort_by", ("price", "departure"))
    lim = check_limit(limit)

    p = SyntheticProvider(session)
    query = {
        "origin": f"{o.name} ({o.code})", "destination": f"{d.name} ({d.code})",
        "date": day_label(day), "passengers": pax, "sort_by": sort,
        **({"max_price_per_person": inr(max_paise)} if max_paise else {}),
    }

    if not p.has_route(o.code, d.code):
        direct = sorted(BY_CODE[c].name for c in BY_CODE if c != o.code and p.has_route(o.code, c))
        hubs = _hub_suggestions(p, o, d)
        return _envelope(
            "flights", query, [],
            f"There are no direct flights from {o.name} to {d.name} in the sample data. "
            f"Direct flights from {o.name} go to: {', '.join(direct)}.",
            (hubs + [f"Search flights from {o.name} to one of the direct destinations"])[:2],
        )

    offers = p.flights(o.code, d.code, day, pax, now, max_paise)
    if not offers:
        return _envelope("flights", query, [], *_no_flights_help(p, o, d, day, pax, max_paise, now))

    if sort == "price":
        offers.sort(key=lambda x: (x.total_paise, x.starts_at))
    offers = offers[:lim]
    quotes = quote_mod.issue(session, offers, {"search": "flights", **query}, now)
    results = []
    for i, (off, q) in enumerate(zip(offers, quotes), start=1):
        a = off.attrs
        results.append({
            "option": i,
            **_quote_fields(q),
            **compact_terms(off.total_paise, off.starts_at, now),
            "price_per_person": inr(off.unit_total_paise),
            "flight": off.title,
            "airline": a.get("airline"),
            "from": BY_CODE[off.origin_code].name,
            "to": BY_CODE[off.city_code].name,
            "departs": ist(off.starts_at),
            "arrives": ist(off.ends_at),
            "duration": _duration(a.get("duration_min", 0)),
            "stops": "non-stop" if a.get("stops", 0) == 0 else f"{a['stops']} stop(s)",
            "checked_bag": f"{a.get('checked_bag_kg', 15)} kg",
            "seats": _left(off.capacity_left, "seats"),
        })
    quote_mod.purge_expired(session, now)
    return _envelope("flights", query, results)


def _no_flights_help(p: InventoryProvider, o: CityInfo, d: CityInfo, day: date, pax: int,
                     max_paise: int | None, now: datetime) -> tuple[str, list[str]]:
    alts: list[str] = []
    if max_paise is not None:
        cheaper = p.flights(o.code, d.code, day, pax, now, None)
        if cheaper:
            cheapest = min(x.unit_total_paise for x in cheaper)
            return (
                f"No flights from {o.name} to {d.name} on {day_label(day)} are at or under "
                f"{inr(max_paise)} per person.",
                [f"The cheapest that day is {inr(cheapest)} per person: search again "
                 f"without max_price_rupees",
                 "Try a nearby date, where fares may be lower"],
            )
    nearby = [day + timedelta(days=k) for k in (-3, -2, -1, 1, 2, 3)]
    nearby = [x for x in nearby if now.date() <= x <= WINDOW_END]
    found = p.flight_days_with_seats(o.code, d.code, nearby, pax, now)
    for x in sorted(found, key=lambda x: (abs((x - day).days), x))[:2]:
        alts.append(f"Try {day_label(x)}: {found[x]} flight(s) with {pax} seat(s) free")
    if len(alts) < 2:
        alts.append("Try fewer passengers, or split the group across flights")
    return (
        f"No flights from {o.name} to {d.name} on {day_label(day)} have {pax} seat(s) free.",
        alts[:2],
    )


# --- stays -----------------------------------------------------------------


def search_stays(session: Session, *, city: str, check_in: str, check_out: str, guests: int,
                 max_price_per_night_rupees: float | None, min_rating: float | None,
                 sort_by: str, limit: int, now: datetime) -> dict[str, Any]:
    c = resolve_city(city)
    ci = parse_day(check_in, "check-in date", now)
    co = parse_day(check_out, "check-out date", now, allow_window_end_plus_one=False)
    if co <= ci:
        raise DomainError(
            f"The check-out date ({day_label(co)}) must be after the check-in date ({day_label(ci)}).",
            ["Swap the two dates if they were given the wrong way round",
             "Ask the user how many nights they want"],
        )
    nights = (co - ci).days
    if nights > 30:
        raise DomainError(
            f"That is {nights} nights. Stays can be at most 30 nights.",
            ["Split the stay into two searches", "Shorten the stay"],
        )
    g = check_count(guests, "guests", 1, 8)
    rooms = math.ceil(g / 2)
    max_paise = check_price(max_price_per_night_rupees, "max price per night")
    if min_rating is not None and not (isinstance(min_rating, (int, float)) and 1 <= min_rating <= 5):
        raise DomainError(
            f"min_rating must be a number from 1 to 5; got {min_rating!r}.",
            ["Use min_rating=4 for well-rated hotels", "Leave it out to see all hotels"],
        )
    sort = check_choice(sort_by, "sort_by", ("price", "rating"))
    lim = check_limit(limit)

    p = SyntheticProvider(session)
    query = {
        "city": f"{c.name} ({c.code})", "check_in": day_label(ci), "check_out": day_label(co),
        "nights": nights, "guests": g, "rooms": rooms, "sort_by": sort,
        **({"max_price_per_night": inr(max_paise)} if max_paise else {}),
        **({"min_rating": min_rating} if min_rating is not None else {}),
    }
    offers = p.stays(c.code, ci, co, rooms, max_paise, min_rating)
    if not offers:
        any_rooms = p.stays(c.code, ci, co, rooms, None, None)
        if any_rooms and (max_paise is not None or min_rating is not None):
            cheapest = min(any_rooms, key=lambda x: x.unit_total_paise)
            return _envelope(
                "stays", query, [],
                f"No hotel in {c.name} matches those filters for {nights} night(s).",
                [f"Without filters, the cheapest is {cheapest.title} at "
                 f"{inr(cheapest.unit_total_paise // nights)} a night",
                 "Relax max_price_per_night_rupees or min_rating"],
            )
        return _envelope(
            "stays", query, [],
            f"No hotel in {c.name} has {rooms} room(s) free on every night from "
            f"{day_label(ci)} to {day_label(co)}.",
            ["Try moving the dates by a day or two",
             "Try fewer rooms, or split the stay across two hotels"],
        )

    if sort == "price":
        offers.sort(key=lambda x: (x.total_paise, x.title))
    else:
        offers.sort(key=lambda x: (-(x.rating or 0), x.total_paise))
    offers = offers[:lim]
    quotes = quote_mod.issue(session, offers, {"search": "stays", **query}, now)
    results = []
    for i, (off, q) in enumerate(zip(offers, quotes), start=1):
        a = off.attrs
        results.append({
            "option": i,
            **_quote_fields(q),
            **compact_terms(off.total_paise, off.starts_at, now),
            "hotel": off.title,
            "area": a.get("area"),
            "rating": float(off.rating) if off.rating is not None else None,
            "tier": a.get("tier"),
            "average_per_night": inr(off.unit_total_paise // nights),
            "nights": nights,
            "rooms": rooms,
            "room_type": a.get("room_type"),
            "breakfast_included": a.get("breakfast_included"),
            "amenities": a.get("amenities", []),
            "check_in": f"{day_label(ci)}, from {ist_time(off.starts_at)} IST",
            "check_out": f"{day_label(co)}, by {ist_time(off.ends_at)} IST",
            "rooms_available": _left(off.capacity_left, "rooms"),
        })
    quote_mod.purge_expired(session, now)
    return _envelope("stays", query, results)


# --- activities ------------------------------------------------------------


def search_activities(session: Session, *, city: str, date: str, participants: int,
                      category: str | None, max_price_rupees: float | None, sort_by: str,
                      limit: int, now: datetime) -> dict[str, Any]:
    c = resolve_city(city)
    day = parse_day(date, "activity date", now)
    n = check_count(participants, "participants", 1, 12)
    cat = check_choice(category, "category", ACTIVITY_CATEGORIES) if category else None
    max_paise = check_price(max_price_rupees, "max price per person")
    sort = check_choice(sort_by, "sort_by", ("time", "price", "rating"))
    lim = check_limit(limit)

    p = SyntheticProvider(session)
    query = {
        "city": f"{c.name} ({c.code})", "date": day_label(day), "participants": n,
        "sort_by": sort,
        **({"category": cat} if cat else {}),
        **({"max_price_per_person": inr(max_paise)} if max_paise else {}),
    }
    offers = p.activities(c.code, day, n, now, cat, max_paise)
    if not offers:
        alts = []
        if cat or max_paise:
            unfiltered = p.activities(c.code, day, n, now, None, None)
            if unfiltered:
                alts.append(f"Without filters there are {len(unfiltered)} option(s) that day")
        nxt = day + timedelta(days=1)
        if nxt <= WINDOW_END and p.activities(c.code, nxt, n, now, cat, max_paise):
            alts.append(f"Try {day_label(nxt)}, which has availability")
        alts.append("Try fewer participants or another category")
        return _envelope(
            "activities", query, [],
            f"No activities in {c.name} on {day_label(day)} match, with {n} spot(s) free.",
            alts[:2],
        )

    if sort == "price":
        offers.sort(key=lambda x: (x.total_paise, x.starts_at))
    elif sort == "rating":
        offers.sort(key=lambda x: (-(x.rating or 0), x.starts_at))
    offers = offers[:lim]
    quotes = quote_mod.issue(session, offers, {"search": "activities", **query}, now)
    results = []
    for i, (off, q) in enumerate(zip(offers, quotes), start=1):
        a = off.attrs
        results.append({
            "option": i,
            **_quote_fields(q),
            **compact_terms(off.total_paise, off.starts_at, now),
            "price_per_person": inr(off.unit_total_paise),
            "activity": off.title,
            "category": a.get("category"),
            "rating": float(off.rating) if off.rating is not None else None,
            "starts": ist(off.starts_at),
            "ends": ist(off.ends_at),
            "duration": _duration(a.get("duration_min", 0)),
            "meeting_point": a.get("meeting_point"),
            "spots": _left(off.capacity_left, "spots"),
        })
    quote_mod.purge_expired(session, now)
    return _envelope("activities", query, results)


def window_note() -> str:
    return f"Sample data covers {window_text()}."
