"""Inventory generated on demand, deterministically (D49). All of it is sample data.

The legacy seed (seed.py) pre-generates the original ten Indian cities for Dec 2026 to
Mar 2027. Everything else is generated the first time a search needs it, one *scope* at a
time: a route-day (F:BOM:LHR:2027-04-15), a city-night (S:CDG:2027-04-15) or a city-day
(A:CDG:2027-04-15). A scope's rows come only from random.Random(f"{GEN_SEED}:{scope}") and
the city's fixed definitions, so any machine produces identical rows. They are inserted with
ON CONFLICT DO NOTHING in the caller's transaction and never changed afterwards: capacity,
quotes, bookings and receipt checks work on them exactly as on seeded rows.

Airlines, properties and tours are fictional (D19); cities, airports and time zones are real.
"""

from __future__ import annotations

import math
import random
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from functools import lru_cache
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from receipts import seed
from receipts.config import GEN_SEED, GEN_VERSION, HORIZON_DAYS, IST, WINDOW_END, WINDOW_START
from receipts.domain import routes
from receipts.domain.cities import BY_CODE, LEGACY_CODES, CityInfo, distance_km, zone
from receipts.models import Inventory, InventoryScope

PROVIDER = "synthetic-g"
EARLIEST = date(2026, 11, 1)

GLOBAL_AIRLINES = (
    ("AV", "Aurora Vista"), ("NB", "Northbound Air"), ("CJ", "Cirrus Jet"),
    ("MR", "Meridian Airways"), ("ZP", "Zephyr Pacific"), ("HL", "Horizon Lines"),
)
HIGH_COST = frozenset(
    "US GB FR DE CH NO SE DK JP AU NZ SG AE NL IT ES CA IE AT BE FI IS HK IL KR QA LU MC "
    "BH KW BM BS".split())
LOW_COST = frozenset("NP BD PK LK VN KH LA MM ID PH EG MA KE ET TZ UG NG GH BO PE CO".split())

PREFIXES = (
    "Harbour", "Cedar", "Olive", "Linden", "Azure", "Juniper", "Maple", "Coral", "Willow",
    "Sterling", "Aster", "Saffron", "Ivory", "Laurel", "Riverstone", "Palm", "Amber",
    "Seabreeze", "Orchard", "Granite", "Lantern", "Meadow", "Skyline", "Tidewater",
)
# D54: neighbourhoods are real where attractions.PLACES knows them (and seed.AREAS for the
# original ten); elsewhere the area is described plainly, never an invented place name.
STAY_PREFIX, ACT_PREFIX = "GH", "GX"  # v2 product codes; v1 (GS-, GA-) rows stay for receipts
AMENITY_POOL = ("wifi", "air conditioning", "pool", "gym", "airport shuttle", "spa",
                "restaurant", "kitchen", "laundry", "free parking", "garden", "bar")

# property_type: (name word, nightly base range in rupees before the city factor,
# rating range, max guests per unit, unit description, capacity range, breakfast)
PROPERTY_TYPES: dict[str, tuple[str, tuple[int, int], tuple[float, float], int, str,
                                tuple[int, int], bool]] = {
    "hotel": ("Hotel", (2600, 7000), (3.6, 4.6), 2, "double room", (4, 12), True),
    "resort": ("Resort & Spa", (9000, 17000), (4.2, 4.8), 2, "double room", (4, 12), True),
    "villa": ("Villas", (14000, 26000), (4.3, 4.9), 6, "entire villa, 3 bedrooms", (1, 3), False),
    "apartment": ("Apartments", (4200, 8000), (3.9, 4.6), 4, "2-bedroom apartment", (2, 6), False),
    "hostel": ("Hostel", (900, 1800), (3.7, 4.5), 1, "bed in a shared dorm", (8, 24), False),
    "homestay": ("Homestay", (2800, 4800), (4.2, 4.8), 2, "double room in a family home",
                 (1, 4), True),
}
PROPERTY_TYPE_NAMES = tuple(PROPERTY_TYPES)
HOTEL_STYLES = {  # tier: (name word, price scale)
    "budget": ("Inn", 0.55), "value": ("Hotel", 0.8), "mid": ("Hotel", 1.0),
    "upscale": ("Grand Hotel", 1.7), "luxury": ("Palace Hotel", 2.6),
    "boutique": ("Boutique Hotel", 1.4),
}

# key, name, category, minutes, base rupees, start times, closed weekday (0=Mon) or None
ACTIVITY_TEMPLATES: tuple[tuple[str, str, str, int, int, tuple[time, ...], int | None], ...] = (
    ("walk", "{c} old town walking tour", "heritage", 150, 1200, (time(9, 0), time(15, 0)), None),
    ("food", "{c} street food tasting", "food", 180, 1800, (time(17, 30),), None),
    ("cook", "{c} market visit and cooking class", "food", 210, 2600, (time(10, 0),), None),
    ("museum", "{c} museum highlights with a guide", "culture", 120, 1400,
     (time(10, 30), time(14, 0)), 0),
    ("show", "Evening music and dance show in {c}", "culture", 120, 1600, (time(19, 30),), None),
    ("bike", "{c} highlights by bike", "adventure", 180, 1700, (time(8, 30),), None),
    ("sunrise", "Sunrise viewpoint walk above {c}", "nature", 150, 1000, (time(5, 45),), None),
    ("cruise", "Sunset boat cruise in {c}", "nature", 90, 2200, (time(17, 0),), None),
    ("daytrip", "Countryside day trip from {c}", "adventure", 480, 3800, (time(8, 0),), None),
    ("landmarks", "{c} landmarks and photo stops tour", "heritage", 240, 2000,
     (time(9, 30),), None),
    ("garden", "Parks and gardens walk in {c}", "nature", 120, 800, (time(8, 0),), None),
    ("night", "{c} night lights tour", "culture", 150, 1900, (time(20, 0),), None),
)
# Transfers are activities with category 'transfer' (D52), so they book, change, cancel
# and repair through the existing activity paths. Price is per traveller.
# Transfers are activities with category 'transfer' (D52, D54), so they book, change,
# cancel and repair through the existing activity paths. Shared shuttles are priced per
# traveller; a private car per car, for up to 3 travellers (max_per_unit).
TRANSFERS = (
    # key, direction, vehicle, minutes, base rupees, max travellers per unit, start times
    ("T1", "to_city", "shared shuttle", 50, 600, 1, tuple(time(h, 0) for h in range(6, 24, 2))),
    ("T2", "to_airport", "shared shuttle", 50, 600, 1, tuple(time(h, 0) for h in range(5, 23, 2))),
    ("T3", "to_city", "private car", 40, 2400, 3, tuple(time(h, 0) for h in range(6, 24, 1))),
    ("T4", "to_airport", "private car", 40, 2400, 3, tuple(time(h, 0) for h in range(4, 23, 1))),
)
REAL_VS_SAMPLE = ("Real place; the tour, its time, price and availability are sample data.")


def _rng(*parts: object) -> random.Random:
    return random.Random(":".join([str(GEN_SEED), *map(str, parts)]))


def cost_factor(c: CityInfo) -> float:
    base = 1.0 if c.country_code == "IN" else (
        2.4 if c.country_code in HIGH_COST else 1.1 if c.country_code in LOW_COST else 1.6)
    return base * {"hub": 1.15, "major": 1.0, "regional": 0.85}[c.tier]


def season(day: date, c: CityInfo) -> float:
    f = 1.0
    if (day.month == 12 and day.day >= 20) or (day.month == 1 and day.day <= 5):
        f *= 1.3
    elif (c.lat >= 0 and day.month in (7, 8)) or (c.lat < 0 and day.month in (1, 2)):
        f *= 1.15
    if day.weekday() >= 4:
        f *= 1.1
    return f


def _at(day: date, t: time, c: CityInfo) -> datetime:
    return datetime.combine(day, t, tzinfo=zone(c.tz))


def _capacity(r: random.Random, low: int, high: int) -> int:
    return r.randint(1, 2) if r.random() < seed.SCARCE_RATE else r.randint(low, high)


def _row(**kw: Any) -> dict[str, Any]:
    kw.setdefault("provider", PROVIDER)
    kw.setdefault("origin_code", None)
    kw.setdefault("rating", None)
    kw["capacity_left"] = kw["capacity_total"]
    return kw


def _in_legacy_window(day: date) -> bool:
    return WINDOW_START <= day <= WINDOW_END


# --- flights -------------------------------------------------------------------------


@lru_cache(maxsize=1)
def _legacy_defs() -> dict[tuple[str, str], list[dict[str, Any]]]:
    out: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for fd in seed.legacy_flight_defs():
        out.setdefault((fd["o"].code, fd["d"].code), []).append(fd)
    return out


@lru_cache(maxsize=4096)
def flight_defs(o_code: str, d_code: str) -> tuple[dict[str, Any], ...]:
    o, d = BY_CODE[o_code], BY_CODE[d_code]
    r = _rng("R", o.code, d.code)
    km = distance_km(o, d)
    domestic_in = o.country_code == d.country_code == "IN"
    airlines = seed.AIRLINES if domestic_in else GLOBAL_AIRLINES
    if km > 6000:
        n = r.randint(2, 3) if o.tier == d.tier == "hub" else r.randint(1, 2)
    elif o.tier == "hub" and d.tier == "hub":
        n = r.randint(3, 5)
    else:
        n = r.randint(2, 3)
    minutes = 35 + km / 12.5 if km < 3000 else 45 + km / 13.5
    duration = int(round(minutes / 5) * 5)
    base = 1500 + km * 4.0 if domestic_in else 4000 + km * 3.0
    slots = sorted(r.sample(seed.DEPARTURE_SLOTS, n))
    number = r.randint(100, 8900)
    defs = []
    for i, dep in enumerate(slots):
        code, airline = airlines[r.randrange(len(airlines))]
        flight_no = f"{code}{number + i}"
        defs.append({
            "o": o, "d": d, "dep": dep, "airline": airline, "flight_no": flight_no,
            "product_code": f"{flight_no}-{o.code}{d.code}", "duration": duration,
            "base": base, "odd_hour": dep.hour < 7 or dep.hour >= 21, "km": km,
            "international": o.country_code != d.country_code,
        })
    return tuple(defs)


def flight_rows(o_code: str, d_code: str, day: date) -> list[dict[str, Any]]:
    if (o_code, d_code) in _legacy_defs():  # the original ten: same flights, later dates
        return [seed.legacy_flight_row(fd, day, provider=PROVIDER)
                for fd in _legacy_defs()[(o_code, d_code)]]
    rows = []
    for fd in flight_defs(o_code, d_code):
        r = _rng("F", fd["product_code"], day.isoformat())
        fare = fd["base"] * season(day, fd["d"]) * r.uniform(0.85, 1.3)
        fare *= 0.9 if fd["odd_hour"] else 1.0
        rupees = max(1499, int(round(fare)))
        start = _at(day, fd["dep"], fd["o"])
        rows.append(_row(
            id=f"GF-{o_code}{d_code}-{fd['flight_no']}-{day:%Y%m%d}",
            kind="flight", product_code=fd["product_code"],
            title=f"{fd['airline']} {fd['flight_no']}",
            city_code=d_code, origin_code=o_code,
            starts_at=start, ends_at=start + timedelta(minutes=fd["duration"]),
            price_paise=rupees * 100,
            capacity_total=_capacity(r, 20, 90) if fd["international"] else _capacity(r, 18, 60),
            attrs={
                "airline": fd["airline"], "flight_no": fd["flight_no"],
                "duration_min": fd["duration"], "stops": 0, "cabin": "economy",
                "checked_bag_kg": 23 if fd["international"] else 15,
                "departs_tz": fd["o"].tz, "arrives_tz": fd["d"].tz,
            },
        ))
    return rows


# --- stays ---------------------------------------------------------------------------


def _areas(c: CityInfo) -> tuple[str, ...]:
    from receipts.domain import attractions

    if c.code in seed.AREAS:
        return seed.AREAS[c.code]
    return attractions.neighbourhoods(c.code) or (
        f"central {c.name}", f"near {c.airports[0] if c.airports else c.code} airport")


def _plan_for(c: CityInfo) -> list[tuple[str, str]]:
    """(property_type, tier) for each property. More variety where demand is (D54)."""
    if c.code in LEGACY_CODES:  # the seed already has five hotels here: add other kinds
        extra = [("villa", "luxury"), ("resort", "luxury"), ("homestay", "mid")] if c.leisure \
            else [("apartment", "mid"), ("homestay", "mid"), ("hotel", "boutique")]
        return extra
    if c.tier == "hub":
        plan = [("hotel", t) for t in ("budget", "value", "mid", "upscale", "luxury", "boutique")]
        plan += [("apartment", "mid"), ("apartment", "upscale"), ("hostel", "budget"),
                 ("homestay", "mid")]
    elif c.tier == "major":
        plan = [("hotel", t) for t in ("budget", "mid", "upscale", "boutique")]
        plan += [("apartment", "mid"), ("hostel", "budget"), ("homestay", "mid")]
    else:
        plan = [("hotel", t) for t in ("budget", "mid", "upscale")]
        plan += [("homestay", "mid"), ("apartment", "mid")]
    if c.leisure:
        plan += [("resort", "luxury"), ("villa", "luxury"), ("resort", "upscale")]
    return plan


@lru_cache(maxsize=1024)
def property_defs(code: str) -> tuple[dict[str, Any], ...]:
    c = BY_CODE[code]
    r = _rng("P2", code)
    plan = _plan_for(c)
    prefixes = r.sample(PREFIXES, len(plan))
    areas = _areas(c)
    defs = []
    for n, ((ptype, tier), prefix) in enumerate(zip(plan, prefixes), start=1):
        word, (lo, hi), (rlo, rhi), guests, unit, cap, breakfast = PROPERTY_TYPES[ptype]
        scale = 1.0
        if ptype == "hotel":
            word, scale = HOTEL_STYLES[tier]
            rlo, rhi = {"budget": (3.4, 3.9), "value": (3.7, 4.1), "mid": (3.9, 4.4),
                        "upscale": (4.2, 4.7), "luxury": (4.5, 4.9),
                        "boutique": (4.3, 4.8)}[tier]
        elif tier == "upscale":
            scale = 0.75
        amen = {"villa": ["private pool", "kitchen", "garden", "wifi"],
                "apartment": ["kitchen", "laundry", "wifi"],
                "hostel": ["wifi", "laundry"],
                "resort": ["pool", "spa", "restaurant", "wifi"]}.get(ptype, ["wifi"])
        if ptype == "hotel" and tier in ("upscale", "luxury"):
            amen += ["gym", "restaurant", "spa"]
        amen = sorted(set(amen) | set(r.sample(AMENITY_POOL, 2)))
        defs.append({
            "n": n, "type": ptype, "tier": tier,
            "name": f"{prefix} {word} {c.name}",
            "base": int(r.randint(lo, hi) * scale * cost_factor(c)),
            "rating": Decimal(str(round(r.uniform(rlo, rhi), 1))),
            "area": r.choice(areas), "amenities": amen,
            "breakfast": breakfast or (ptype == "hotel" and tier != "budget"),
            "max_guests": guests, "unit": unit, "cap": cap,
            "bedrooms": 3 if ptype == "villa" else 2 if ptype == "apartment" else 1,
        })
    return tuple(defs)


def stay_rows(code: str, night: date) -> list[dict[str, Any]]:
    c = BY_CODE[code]
    rows: list[dict[str, Any]] = []
    if code in LEGACY_CODES and not (WINDOW_START <= night < WINDOW_END):
        rows += [seed.legacy_stay_row(c, h, night, provider=PROVIDER) for h in seed._hotels(c)]
    for p in property_defs(code):
        pc = f"{STAY_PREFIX}-{code}-P{p['n']}"
        r = _rng("S", pc, night.isoformat())
        rupees = int(round(p["base"] * season(night, c) * r.uniform(0.92, 1.12)))
        rows.append(_row(
            id=f"{pc}-{night:%Y%m%d}", kind="stay", product_code=pc, title=p["name"],
            city_code=code, starts_at=_at(night, time(14, 0), c),
            ends_at=_at(night + timedelta(days=1), time(11, 0), c),
            price_paise=max(rupees, 500) * 100, capacity_total=_capacity(r, *p["cap"]),
            rating=p["rating"],
            attrs={
                "hotel": p["name"], "property_type": p["type"], "tier": p["tier"],
                "area": p["area"], "amenities": p["amenities"],
                "breakfast_included": p["breakfast"], "room_type": p["unit"],
                "max_guests_per_room": p["max_guests"], "bedrooms": p["bedrooms"],
                "tz": c.tz, "source": "Fictional property in a real city; sample data.",
            },
        ))
    return rows


# --- activities and transfers --------------------------------------------------------


@lru_cache(maxsize=1024)
def activity_defs(code: str) -> tuple[tuple[int, tuple], ...]:
    """(n, (key, name, category, minutes, base, starts, closed)). Curated real places where
    known (D54), else generic tours named after the city. None for the original ten: the
    seed's own (real) activities continue there."""
    from receipts.domain import attractions

    if code in LEGACY_CODES:
        return ()
    if attractions.known(code):
        return tuple((n, ("real", name, cat, minutes, base, starts, None))
                     for n, (name, cat, minutes, base, starts)
                     in enumerate(attractions.tours(code), start=1))
    r = _rng("AD", code)
    picks = r.sample(range(len(ACTIVITY_TEMPLATES)), 7)
    return tuple((n, ACTIVITY_TEMPLATES[i]) for n, i in enumerate(sorted(picks), start=1))


def _activity(c: CityInfo, pc: str, day: date, st: time, title: str, category: str,
              minutes: int, base: int, rating: Decimal, meeting: str,
              cap: tuple[int, int], extra: dict[str, Any] | None = None) -> dict[str, Any]:
    r = _rng("A", pc, day.isoformat(), st.strftime("%H%M"))
    rupees = int(round(base * cost_factor(c) * season(day, c) * r.uniform(0.95, 1.1)))
    start = _at(day, st, c)
    return _row(
        id=f"{pc}-{day:%Y%m%d}-{st:%H%M}", kind="activity", product_code=pc,
        title=title, city_code=c.code, starts_at=start,
        ends_at=start + timedelta(minutes=minutes), price_paise=max(rupees, 200) * 100,
        capacity_total=_capacity(r, *cap), rating=rating,
        attrs={"category": category, "duration_min": minutes, "meeting_point": meeting,
               "tz": c.tz, **(extra or {})},
    )


def activity_rows(code: str, day: date) -> list[dict[str, Any]]:
    c = BY_CODE[code]
    rows: list[dict[str, Any]] = []
    if code in LEGACY_CODES and not _in_legacy_window(day):
        rows += seed.legacy_activity_rows(c, day, provider=PROVIDER)
    areas = _areas(c)
    for n, (key, name, category, minutes, base, starts, closed) in activity_defs(code):
        if closed is not None and day.weekday() == closed:
            continue
        pc = f"{ACT_PREFIX}-{code}-A{n}"
        rr = _rng("AR", pc)
        rating = Decimal(str(round(rr.uniform(4.0, 4.9), 1)))
        real = key == "real"
        meeting = ("At the venue; exact meeting point sent on booking" if real
                   else f"{rr.choice(areas)} (details on booking)")
        extra = {"source": REAL_VS_SAMPLE} if real else {
            "source": "Generic sample tour; no specific venue."}
        for st in starts:
            rows.append(_activity(c, pc, day, st, name.format(c=c.name), category, minutes,
                                  base, rating, meeting, (10, 30), extra))
    airport = c.airports[0] if c.airports else c.code
    for key, direction, vehicle, minutes, base, per_unit, starts in TRANSFERS:
        pc = f"{ACT_PREFIX}-{code}-{key}"
        rating = Decimal(str(round(_rng("AR", pc).uniform(4.1, 4.7), 1)))
        if direction == "to_city":
            title = f"{vehicle.capitalize()}, {airport} airport to central {c.name}"
            meeting = f"Arrivals hall, {airport} airport"
        else:
            title = f"{vehicle.capitalize()}, central {c.name} to {airport} airport"
            meeting = f"Your hotel lobby in {c.name}"
        if per_unit > 1:
            title += f" (per car, up to {per_unit} travellers)"
        for st in starts:
            rows.append(_activity(
                c, pc, day, st, title, "transfer", minutes, base, rating, meeting,
                (6, 14) if per_unit == 1 else (2, 6),
                {"direction": direction, "vehicle": vehicle, "max_per_unit": per_unit,
                 "airport": airport, "priced_per": "car" if per_unit > 1 else "traveller",
                 "source": "Real airport; the transfer service is sample data."}))
    return rows


# --- ensure: the hook every provider search calls first -----------------------------


def _horizon_ok(day: date) -> bool:
    last = datetime.now(IST).date() + timedelta(days=HORIZON_DAYS + 45)
    return EARLIEST <= day <= last


def _ensure(session: Session, wanted: dict[str, Callable[[], list[dict[str, Any]]]]) -> int:
    """Generate every scope in `wanted` that is not in the database yet. Returns rows added.
    Sorted so concurrent callers take row locks in the same order (no deadlock)."""
    if not wanted:
        return 0
    have = set(session.scalars(select(InventoryScope.scope)
                               .where(InventoryScope.scope.in_(list(wanted)))))
    added = 0
    for scope in sorted(set(wanted) - have):
        rows = sorted(wanted[scope](), key=lambda r: r["id"])
        if rows:
            session.execute(pg_insert(Inventory).values(rows)
                            .on_conflict_do_nothing(index_elements=["id"]))
        session.execute(pg_insert(InventoryScope)
                        .values(scope=scope, gen_version=GEN_VERSION, rows=len(rows))
                        .on_conflict_do_nothing(index_elements=["scope"]))
        added += len(rows)
    return added


def ensure_flights(session: Session, origin: str, destination: str, days: list[date]) -> int:
    if origin not in BY_CODE or destination not in BY_CODE:
        return 0
    if not routes.has_route(origin, destination):
        return 0
    legacy = origin in LEGACY_CODES and destination in LEGACY_CODES
    wanted = {
        f"F:{origin}:{destination}:{d.isoformat()}":
            (lambda d=d: flight_rows(origin, destination, d))
        for d in days if _horizon_ok(d) and not (legacy and _in_legacy_window(d))
    }
    return _ensure(session, wanted)


def ensure_stays(session: Session, city: str, nights: list[date]) -> int:
    if city not in BY_CODE:
        return 0
    wanted = {f"S2:{city}:{n.isoformat()}": (lambda n=n: stay_rows(city, n))
              for n in nights if _horizon_ok(n)}
    return _ensure(session, wanted)


def ensure_activities(session: Session, city: str, days: list[date]) -> int:
    if city not in BY_CODE:
        return 0
    wanted = {f"A2:{city}:{d.isoformat()}": (lambda d=d: activity_rows(city, d))
              for d in days if _horizon_ok(d)}
    return _ensure(session, wanted)


def units_needed(guests: int, max_guests_per_unit: int | None) -> int:
    return math.ceil(guests / max(1, int(max_guests_per_unit or 2)))
