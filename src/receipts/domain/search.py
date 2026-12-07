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

from receipts.domain import quotes as quote_mod
from receipts.domain import routes
from receipts.domain.cities import BY_CODE, TIER_RANK, CityInfo, distance_km, resolve_city
from receipts.domain.formatting import (
    check_choice, check_count, check_limit, check_price, day_label, horizon_end, inr, ist,
    local, local_time, parse_day, rupees, window_text,
)
from receipts.domain.generate import PROPERTY_TYPE_NAMES, units_needed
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
ACTIVITY_CATEGORIES = ("food", "heritage", "culture", "nature", "adventure", "shopping",
                       "transfer")
DIRECTIONS = ("to_city", "to_airport")


def _duration(minutes: int) -> str:
    h, m = divmod(int(minutes), 60)
    return f"{h}h {m:02d}m" if h else f"{m}m"


def _start_tz(off: Offer) -> str:
    c = BY_CODE.get(off.origin_code or off.city_code)
    return c.tz if c else "Asia/Kolkata"


def _basis(total: int, each: int, n: int, who: str) -> str:
    """'₹60,586 total for 2 passengers (₹30,293 each)' (D53: no ambiguous 'price')."""
    plural = {"person": "people"}.get(who, who + "s") if n != 1 else who
    return (f"{inr(total)} total for {n} {plural}"
            + (f" ({inr(each)} each)" if n != 1 else ""))


def _unit_word(attrs: dict[str, Any], n: int = 2) -> str:
    unit = {"villa": "villa", "apartment": "apartment", "hostel": "bed"}.get(
        attrs.get("property_type", "hotel"), "room")
    return unit if n == 1 else unit + "(s)"


def _left(n: int, noun: str) -> str:
    """'only 1 seat left', 'only 3 seats left', '40 seats left'."""
    word = noun if n != 1 else noun[:-1]
    return f"only {n} {word} left" if n <= 3 else f"{n} {word} left"


def _quote_fields(q) -> dict[str, Any]:
    from receipts.domain import fx

    return {
        "quote_id": q.id,
        "quoted_price_inr": rupees(q.price_paise),
        "quoted_price": inr(q.price_paise),
        "indicative": fx.text(q.price_paise),  # D56: display only; charged in rupees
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
        from receipts.domain import fx

        out["fx_note"] = fx.NOTE
        out["cancellation_note"] = CANCELLATION_NOTE
        out["next_step"] = NEXT_STEP
    else:
        out["message"] = message or "No options matched."
        out["alternatives"] = alternatives or []
    return out


# --- flights ---------------------------------------------------------------


def _hub_suggestions(p: InventoryProvider, o: CityInfo, d: CityInfo) -> list[str]:
    """'Fly Goa to Mumbai, then Mumbai to Jaipur (two searches)': from the in-memory route
    network (D49), so it costs no queries."""
    out = []
    for path in routes.paths(o.code, d.code):
        legs = [o, *path, d]
        hops = ", then ".join(f"{a.name} to {b.name}" for a, b in zip(legs, legs[1:]))
        out.append(f"Fly {hops} ({len(legs) - 1} searches)")
    return out


def _direct_list(o: CityInfo) -> str:
    """The direct destinations from a city, hubs and nearest first, at most 8."""
    ds = [BY_CODE[c] for c in routes.destinations_from(o.code)]
    ds.sort(key=lambda c: (TIER_RANK[c.tier], distance_km(o, c)))
    names = [c.name for c in ds[:8]]
    more = f" and {len(ds) - 8} more" if len(ds) > 8 else ""
    return ", ".join(sorted(names)) + more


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
        hubs = _hub_suggestions(p, o, d)
        return _envelope(
            "flights", query, [],
            f"There are no direct flights from {o.name} to {d.name} in the sample data. "
            f"Direct flights from {o.name} go to: {_direct_list(o)}.",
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
            **compact_terms(off.total_paise, off.starts_at, now, _start_tz(off)),
            "price_per_person": inr(off.unit_total_paise),
            "price_basis": _basis(off.total_paise, off.unit_total_paise, pax, "passenger"),
            "flight": off.title,
            "airline": a.get("airline"),
            "from": BY_CODE[off.origin_code].name,
            "to": BY_CODE[off.city_code].name,
            "departs": local(off.starts_at, o.tz),
            "arrives": local(off.ends_at, d.tz),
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
    nearby = [x for x in nearby if now.date() <= x <= horizon_end(now)]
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


def _check_stay_filters(property_type: str | None,
                        amenities: list[str] | None) -> tuple[str | None, list[str]]:
    ptype = check_choice(property_type, "property_type", PROPERTY_TYPE_NAMES) if property_type else None
    wanted = [a.strip().lower() for a in (amenities or []) if a and a.strip()]
    if len(wanted) > 5:
        raise DomainError("Give at most 5 amenities.", ["Keep the ones that matter most"])
    return ptype, wanted


def _fits(off: Offer, ptype: str | None, wanted: list[str]) -> bool:
    a = off.attrs
    if ptype and a.get("property_type", "hotel") != ptype:
        return False
    have = {x.lower() for x in a.get("amenities", [])}
    if "breakfast" in wanted and not a.get("breakfast_included"):
        return False
    return all(w in have for w in wanted if w != "breakfast")


def search_stays(session: Session, *, city: str, check_in: str, check_out: str, guests: int,
                 max_price_per_night_rupees: float | None, min_rating: float | None,
                 sort_by: str, limit: int, now: datetime, property_type: str | None = None,
                 amenities: list[str] | None = None,
                 trip_id: str | None = None) -> dict[str, Any]:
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
    ptype, wanted = _check_stay_filters(property_type, amenities)

    p = SyntheticProvider(session)
    query = {
        "city": f"{c.name} ({c.code})", "check_in": day_label(ci), "check_out": day_label(co),
        "nights": nights, "guests": g, "rooms": rooms, "sort_by": sort,
        **({"max_price_per_night": inr(max_paise)} if max_paise else {}),
        **({"min_rating": min_rating} if min_rating is not None else {}),
        **({"property_type": ptype} if ptype else {}),
        **({"amenities": wanted} if wanted else {}),
    }
    # D52: a villa sleeps 6, a dorm bed 1. Ask for one unit, then size each property.
    offers = []
    held = None
    if trip_id:  # D53: moving this trip's own stay: its rooms count as free
        from receipts.domain import trips

        held = trips.get(session, trip_id).id
        query["for_trip"] = "rooms this trip already holds count as available (for a change)"
    for off in p.stays(c.code, ci, co, 1, max_paise, min_rating, held_by_trip=held):
        need = units_needed(g, off.attrs.get("max_guests_per_room"))
        if off.capacity_left >= need and _fits(off, ptype, wanted):
            off.units = need
            offers.append(off)
    if not offers and (ptype or wanted):
        others = p.stays(c.code, ci, co, 1, None, None)
        kinds = sorted({o.attrs.get("property_type", "hotel") for o in others})
        return _envelope(
            "stays", query, [],
            f"No {ptype or 'property'} in {c.name} has "
            + (", ".join(wanted) if wanted else "rooms") + f" free for those dates.",
            [f"Property types in {c.name}: {', '.join(kinds) or 'none free'}",
             "Drop the property_type or amenities filter and search again"],
        )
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
            **compact_terms(off.total_paise, off.starts_at, now, _start_tz(off)),
            "hotel": off.title,
            "property_type": a.get("property_type", "hotel"),
            "area": a.get("area"),
            "rating": float(off.rating) if off.rating is not None else None,
            "tier": a.get("tier"),
            "average_per_night": inr(round(off.unit_total_paise / nights / 100) * 100),
            "price_basis": (f"{inr(off.total_paise)} total for {nights} night(s) × "
                            f"{off.units} {_unit_word(a)}; about "
                            f"{inr(round(off.unit_total_paise / nights / 100) * 100)} "
                            f"per {_unit_word(a, 1)} per night"),
            "nights": nights,
            "rooms": off.units,
            "room_type": a.get("room_type"),
            "max_guests": a.get("max_guests_per_room", 2),
            "breakfast_included": a.get("breakfast_included"),
            "amenities": a.get("amenities", []),
            "check_in": f"{day_label(ci)}, from {local_time(off.starts_at, c.tz)}",
            "check_out": f"{day_label(co)}, by {local_time(off.ends_at, c.tz)}",
            "rooms_available": _left(off.capacity_left, "rooms"),
        })
    quote_mod.purge_expired(session, now)
    return _envelope("stays", query, results)


# --- activities ------------------------------------------------------------


def _after(raw: str | None, day: date, tz: str) -> datetime | None:
    """'14:30' on the search day in the city's own time, or None."""
    if not raw:
        return None
    try:
        hh, mm = (int(x) for x in raw.strip().split(":")[:2])
        if not (0 <= hh < 24 and 0 <= mm < 60):
            raise ValueError
    except ValueError:
        raise DomainError(f"after must be a local time like '14:30'; got '{raw}'.",
                          ["Give the flight's landing time as HH:MM", "Leave it out"]) from None
    from receipts.domain.formatting import day_bounds

    return day_bounds(day, tz)[0].replace(hour=hh, minute=mm)


def search_activities(session: Session, *, city: str, date: str, participants: int,
                      category: str | None, max_price_rupees: float | None, sort_by: str,
                      limit: int, now: datetime, direction: str | None = None,
                      after: str | None = None) -> dict[str, Any]:
    c = resolve_city(city)
    day = parse_day(date, "activity date", now)
    n = check_count(participants, "participants", 1, 12)
    cat = check_choice(category, "category", ACTIVITY_CATEGORIES) if category else None
    max_paise = check_price(max_price_rupees, "max price per person")
    sort = check_choice(sort_by, "sort_by", ("time", "price", "rating"))
    lim = check_limit(limit)
    way = check_choice(direction, "direction", DIRECTIONS) if direction else None
    since = _after(after, day, c.tz)

    p = SyntheticProvider(session)
    query = {
        "city": f"{c.name} ({c.code})", "date": day_label(day), "participants": n,
        "sort_by": sort,
        **({"category": cat} if cat else {}),
        **({"direction": way} if way else {}),
        **({"after": f"{after} local time"} if since else {}),
        **({"max_price_per_person": inr(max_paise)} if max_paise else {}),
    }
    if cat == "transfer":  # D54: a private car carries up to 3, so size per car
        offers = []
        for off in p.activities(c.code, day, 1, max(now, since or now), cat, max_paise):
            per = int(off.attrs.get("max_per_unit") or 1)
            units = units_needed(n, per) if per > 1 else n
            if off.capacity_left >= units and (not way or off.attrs.get("direction") == way):
                off.units = units
                offers.append(off)
    else:
        offers = p.activities(c.code, day, n, max(now, since or now), cat, max_paise)
    if not offers:
        alts = []
        if cat or max_paise:
            unfiltered = p.activities(c.code, day, n, now, None, None)
            if unfiltered:
                alts.append(f"Without filters there are {len(unfiltered)} option(s) that day")
        nxt = day + timedelta(days=1)
        if nxt <= horizon_end(now) and p.activities(c.code, nxt, n, now, cat, max_paise):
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
            **compact_terms(off.total_paise, off.starts_at, now, _start_tz(off)),
            "price_per_person": inr(off.total_paise // n if a.get("priced_per") == "car"
                                    else off.unit_total_paise),
            **({"price_per_car": inr(off.unit_total_paise)} if a.get("priced_per") == "car"
               else {}),
            "price_basis": (
                f"{inr(off.total_paise)} total for {off.units} car(s), up to "
                f"{a.get('max_per_unit')} travellers each" if a.get("priced_per") == "car"
                else _basis(off.total_paise, off.unit_total_paise, n,
                            "traveller" if a.get("category") == "transfer" else "person")),
            "activity": off.title,
            "category": a.get("category"),
            "rating": float(off.rating) if off.rating is not None else None,
            "starts": local(off.starts_at, c.tz),
            "ends": local(off.ends_at, c.tz),
            "duration": _duration(a.get("duration_min", 0)),
            "meeting_point": a.get("meeting_point"),
            "spots": _left(off.capacity_left, "spots"),
        })
    quote_mod.purge_expired(session, now)
    return _envelope("activities", query, results)


def window_note() -> str:
    return f"Sample data covers {window_text()}."  # dates; places: cities.coverage_text()
