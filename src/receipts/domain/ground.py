"""Ground transport (D58): trains, buses and cabs. All of it is sample data.

Generated on demand like flights (D49): one scope per route-day (GT: trains, GB: buses,
GC: intercity cabs) or city-day (GL: local cabs), from random.Random(f"{GEN_SEED}:...") and
the cities' fixed records only, inserted once and never changed. Quotes, capacity, bookings,
receipts and refunds then work on these rows exactly as on flights.

Cities and distances are real; trains, buses, cab services, their times, fares and seats are
synthetic. Road and rail run about 1.35 times the straight-line distance (Pune to Agra:
1,039 km straight, about 1,400 km by rail). Fares are fixed per service, so the same query
always gives the same prices; only seats left vary by day.

Rules (simplest that matches the brief, D58):
- Train: same country, a country with passenger rail, 30 to 2,500 km by rail. 2 to 4
  departures a day. India: SL, 3AC, 2AC, 1AC per person; elsewhere Standard and First.
- Bus: same country, 30 to 1,500 km by road, mostly evening departures; AC sleeper, AC
  seater, non-AC seater, per person.
- Cab, intercity: same country, 30 to 1,500 km by road, per car (sedan up to 4 travellers,
  SUV up to 6). Over 600 km it is a long drive with two drivers (allowance included).
- Cab, local: within one city: a point-to-point ride, or a 4 h / 8 h rental, per car.
"""

from __future__ import annotations

import math
from datetime import date, time, timedelta
from functools import lru_cache
from typing import Any

from sqlalchemy.orm import Session

from receipts.domain.cities import BY_CODE, CityInfo, distance_km
from receipts.domain.generate import _at, _capacity, _ensure, _horizon_ok, _rng, _row, cost_factor

KINDS = ("train", "bus", "cab")
ROUTE_FACTOR = 1.35     # road or rail km per straight-line km
MIN_KM = 30
TRAIN_MAX_KM = 2500
BUS_MAX_KM = 1500
CAB_MAX_KM = 1500
CAB_DAY_KM = 600        # beyond this a cab is a long drive with two drivers
BUS_KMH = 40
CAB_KMH = 50
# Door to door: getting to the station or airport and away from it at the other end.
DOOR_EXTRA_HOURS = {"flight": 2.5, "train": 1.0, "bus": 0.75, "cab": 0.0}
SOURCE_TEXT = "Real cities; the service, its times, fares and seats are sample data."

RAIL_COUNTRIES = frozenset(
    "IN CN JP KR TW DE FR IT ES PT GB IE NL BE LU CH AT CZ SK PL HU RO BG HR SI RS DK SE NO "
    "FI RU UA BY TR EG MA US CA AU TH VN MY PK BD LK UZ KZ IR GR".split())

# code, name, (low, high) rupees per km per person, minimum fare, (low, high) seats, berths?
IN_CLASSES: tuple[tuple[str, str, tuple[float, float], int, tuple[int, int], bool], ...] = (
    ("SL", "Sleeper", (0.45, 0.55), 140, (30, 120), True),
    ("3AC", "AC 3-tier", (1.10, 1.45), 480, (12, 64), True),
    ("2AC", "AC 2-tier", (1.60, 2.00), 690, (6, 40), True),
    ("1AC", "AC first class", (2.70, 3.40), 1150, (2, 16), True),
)
# Elsewhere: rupees per km before the country's cost factor.
INTL_CLASSES: tuple[tuple[str, str, tuple[float, float], int, tuple[int, int], bool], ...] = (
    ("STD", "Standard", (2.2, 2.8), 300, (20, 120), False),
    ("FIRST", "First", (3.8, 4.6), 500, (4, 40), False),
)
CLASS_CODES = tuple(c[0] for c in IN_CLASSES + INTL_CLASSES)
# name, km/h including stops, classes (None: all), premium fare
IN_TRAIN_TYPES = (
    ("Rajdhani Express", 70, ("3AC", "2AC", "1AC"), True),
    ("Duronto Express", 66, ("SL", "3AC", "2AC"), True),
    ("Superfast Express", 60, None, False),
    ("Express", 56, None, False),
    ("Mail", 54, None, False),
)
INTL_TRAIN_TYPES = (("InterCity", 95, None, False), ("Express", 85, None, False),
                    ("Regional Express", 70, None, False))

BUS_OPERATORS = ("Highway Star", "Comfort Line", "Night Rider", "Green Arrow Coaches",
                 "Royal Cruiser", "Swift Roadways", "Silver Line Travels", "Blue Horizon")
# type, (low, high) rupees per km per person, (low, high) seats, berths?
BUS_TYPES = (
    ("AC sleeper", (1.9, 2.7), (2, 30), True),
    ("AC seater", (1.3, 1.9), (2, 40), False),
    ("Non-AC seater", (0.9, 1.3), (2, 45), False),
)
BUS_MIN_FARE = 150

# vehicle, travellers per car, (low, high) rupees per km per car
CAB_VEHICLES = (("Sedan", 4, (11.0, 13.0)), ("SUV", 6, (14.0, 16.0)))
CAB_STARTS = (time(6, 0), time(9, 0), time(14, 0), time(21, 0))
CAB_MIN_KM_BILLED = 80
TWO_DRIVER_ALLOWANCE = 1000
# Local cabs: ride (point to point, up to 20 km) and rental packages, per car before the
# city's cost factor. SUV costs SUV_FACTOR more.
RIDE_BASE = (380, 520)
RIDE_MINUTES = 45
RIDE_STARTS = tuple(time(h, 0) for h in range(6, 24))
RENTALS = ((4, 40, (1500, 1800)), (8, 80, (2500, 3000)))
RENTAL_STARTS = (time(7, 0), time(8, 0), time(9, 0), time(10, 0), time(12, 0), time(14, 0),
                 time(16, 0))
SUV_FACTOR = 1.3
LOCAL_SERVICES = ("local_ride", "local_rental")


def road_km(o: CityInfo, d: CityInfo) -> int:
    return int(round(distance_km(o, d) * ROUTE_FACTOR))


def why_not(kind: str, o: CityInfo, d: CityInfo) -> str | None:
    """None if the sample data has this kind of service between o and d, else why not, in
    plain words."""
    noun = {"train": "trains", "bus": "buses", "cab": "intercity cabs"}[kind]
    if o.country_code != d.country_code:
        return (f"The sample data has {noun} only within one country; {o.name} is in "
                f"{o.country} and {d.name} in {d.country}.")
    if kind == "train" and o.country_code not in RAIL_COUNTRIES:
        return f"The sample data has no passenger trains in {o.country}."
    km = road_km(o, d)
    if km < MIN_KM:
        return (f"{o.name} and {d.name} are only about {km} km apart: too close for "
                f"{noun}.")
    limit = {"train": TRAIN_MAX_KM, "bus": BUS_MAX_KM, "cab": CAB_MAX_KM}[kind]
    if km > limit:
        return (f"{o.name} to {d.name} is about {km:,} km by "
                f"{'rail' if kind == 'train' else 'road'}; sample {noun} go up to "
                f"{limit:,} km.")
    return None


def _round5(x: float) -> int:
    return int(round(x / 5) * 5)


# --- trains ----------------------------------------------------------------------------


@lru_cache(maxsize=4096)
def train_defs(o_code: str, d_code: str) -> tuple[dict[str, Any], ...]:
    o, d = BY_CODE[o_code], BY_CODE[d_code]
    if why_not("train", o, d):
        return ()
    r = _rng("TRN", o.code, d.code)
    km = road_km(o, d)
    india = o.country_code == "IN"
    types = IN_TRAIN_TYPES if india else INTL_TRAIN_TYPES
    classes = IN_CLASSES if india else INTL_CLASSES
    scale = 1.0 if india else cost_factor(o)
    n = r.randint(2, 4)
    hours = ((6, 8, 11, 14, 16, 17, 18, 19, 20, 21, 22, 23) if km > 800
             else tuple(range(5, 23)))
    deps = sorted(time(h, r.choice((0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55)))
                  for h in r.sample(hours, n))
    base_no = r.randint(11001, 22800) if india else r.randint(10000, 89999)
    defs = []
    for i, dep in enumerate(deps):
        name, kmh, only, premium = types[r.randrange(len(types))]
        if india and premium and km < 400:  # premium trains are long-distance
            name, kmh, only, premium = types[2]
        no = f"{base_no + i * 7:05d}"
        minutes = _round5(km / kmh * 60 + 15)
        fares = []
        for code, cname, (lo, hi), floor, seats, berths in classes:
            if only and code not in only:
                continue
            rate = (r.uniform(lo + (hi - lo) * 0.5, hi) if premium
                    else r.uniform(lo, lo + (hi - lo) * 0.7))
            fares.append({"code": code, "name": cname, "seats": seats, "berths": berths,
                          "rupees": max(int(floor * scale), _round5(rate * km * scale))})
        defs.append({"o": o, "d": d, "name": f"{o.name}–{d.name} {name}", "no": no,
                     "dep": dep, "minutes": minutes, "km": km, "classes": tuple(fares)})
    return tuple(defs)


def train_rows(o_code: str, d_code: str, day: date) -> list[dict[str, Any]]:
    rows = []
    for t in train_defs(o_code, d_code):
        start = _at(day, t["dep"], t["o"])
        for c in t["classes"]:
            pc = f"{t['no']}-{o_code}{d_code}-{c['code']}"
            r = _rng("T", pc, day.isoformat())
            rows.append(_row(
                id=f"GT-{o_code}{d_code}-{t['no']}-{c['code']}-{day:%Y%m%d}",
                kind="train", product_code=pc,
                title=f"{t['name']} {t['no']}, {c['code']} ({c['name']})",
                city_code=d_code, origin_code=o_code,
                starts_at=start, ends_at=start + timedelta(minutes=t["minutes"]),
                price_paise=c["rupees"] * 100, capacity_total=_capacity(r, *c["seats"]),
                attrs={"mode": "train", "train_name": t["name"], "train_no": t["no"],
                       "class": c["code"], "class_name": c["name"], "berths": c["berths"],
                       "duration_min": t["minutes"], "distance_km": t["km"],
                       "departs_tz": t["o"].tz, "arrives_tz": t["d"].tz, "source": SOURCE_TEXT},
            ))
    return rows


# --- buses -----------------------------------------------------------------------------


@lru_cache(maxsize=4096)
def bus_defs(o_code: str, d_code: str) -> tuple[dict[str, Any], ...]:
    o, d = BY_CODE[o_code], BY_CODE[d_code]
    if why_not("bus", o, d):
        return ()
    r = _rng("BUS", o.code, d.code)
    km = road_km(o, d)
    scale = 1.0 if o.country_code == "IN" else cost_factor(o)
    n = r.randint(3, 5) if km <= 800 else r.randint(2, 4)
    minutes = _round5(km / BUS_KMH * 60)
    defs = []
    used: set[time] = set()
    for i in range(n):
        evening = r.random() < 0.7
        dep = time(r.randint(17, 23) if evening else r.randint(6, 10), r.choice((0, 15, 30, 45)))
        if dep in used:
            continue
        used.add(dep)
        btype, (lo, hi), seats, berths = BUS_TYPES[r.randrange(len(BUS_TYPES))]
        rupees = max(int(BUS_MIN_FARE * scale), _round5(r.uniform(lo, hi) * km * scale))
        defs.append({"o": o, "d": d, "n": i + 1, "dep": dep, "operator": r.choice(BUS_OPERATORS),
                     "type": btype, "seats": seats, "berths": berths, "rupees": rupees,
                     "minutes": minutes, "km": km})
    return tuple(sorted(defs, key=lambda b: b["dep"]))


def bus_rows(o_code: str, d_code: str, day: date) -> list[dict[str, Any]]:
    rows = []
    for b in bus_defs(o_code, d_code):
        pc = f"B{b['n']}-{o_code}{d_code}"
        r = _rng("B", pc, day.isoformat())
        start = _at(day, b["dep"], b["o"])
        rows.append(_row(
            id=f"GB-{o_code}{d_code}-{b['n']}-{day:%Y%m%d}", kind="bus", product_code=pc,
            title=f"{b['operator']} {b['type']} bus",
            city_code=d_code, origin_code=o_code,
            starts_at=start, ends_at=start + timedelta(minutes=b["minutes"]),
            price_paise=b["rupees"] * 100, capacity_total=_capacity(r, *b["seats"]),
            attrs={"mode": "bus", "operator": b["operator"], "bus_type": b["type"],
                   "berths": b["berths"], "duration_min": b["minutes"], "distance_km": b["km"],
                   "departs_tz": b["o"].tz, "arrives_tz": b["d"].tz, "source": SOURCE_TEXT},
        ))
    return rows


# --- cabs ------------------------------------------------------------------------------


def _cab_minutes(km: int) -> int:
    return _round5(km / CAB_KMH * 60 + 30 * (km // 300))


@lru_cache(maxsize=4096)
def cab_defs(o_code: str, d_code: str) -> tuple[dict[str, Any], ...]:
    o, d = BY_CODE[o_code], BY_CODE[d_code]
    if why_not("cab", o, d):
        return ()
    r = _rng("CAB", o.code, d.code)
    km = road_km(o, d)
    scale = 1.0 if o.country_code == "IN" else cost_factor(o)
    long_drive = km > CAB_DAY_KM
    defs = []
    for vehicle, per_car, (lo, hi) in CAB_VEHICLES:
        rupees = _round5(r.uniform(lo, hi) * max(km, CAB_MIN_KM_BILLED) * scale)
        if long_drive:
            rupees += int(TWO_DRIVER_ALLOWANCE * scale)
        defs.append({"o": o, "d": d, "vehicle": vehicle, "per_car": per_car, "rupees": rupees,
                     "minutes": _cab_minutes(km), "km": km, "long_drive": long_drive})
    return tuple(defs)


def cab_rows(o_code: str, d_code: str, day: date) -> list[dict[str, Any]]:
    rows = []
    for c in cab_defs(o_code, d_code):
        for st in CAB_STARTS:
            pc = f"C{c['vehicle'][:2].upper()}-{o_code}{d_code}"
            r = _rng("C", pc, day.isoformat(), st.strftime("%H%M"))
            start = _at(day, st, c["o"])
            title = (f"{c['vehicle']} cab, {c['o'].name} to {c['d'].name} "
                     f"(per car, up to {c['per_car']} travellers)")
            rows.append(_row(
                id=f"GC-{o_code}{d_code}-{c['vehicle'][:2].upper()}-{day:%Y%m%d}-{st:%H%M}",
                kind="cab", product_code=pc, title=title,
                city_code=d_code, origin_code=o_code,
                starts_at=start, ends_at=start + timedelta(minutes=c["minutes"]),
                price_paise=c["rupees"] * 100, capacity_total=_capacity(r, 2, 6),
                attrs={"mode": "cab", "service": "intercity", "vehicle": c["vehicle"],
                       "max_per_unit": c["per_car"], "priced_per": "car",
                       "duration_min": c["minutes"], "distance_km": c["km"],
                       "two_drivers": c["long_drive"], "pickup": f"Your address in {c['o'].name}",
                       "departs_tz": c["o"].tz, "arrives_tz": c["d"].tz, "source": SOURCE_TEXT},
            ))
    return rows


@lru_cache(maxsize=1024)
def local_defs(code: str) -> tuple[dict[str, Any], ...]:
    c = BY_CODE[code]
    r = _rng("CL", code)
    f = cost_factor(c)
    out = []
    for vehicle, per_car, _ in CAB_VEHICLES:
        v = 1.0 if vehicle == "Sedan" else SUV_FACTOR
        out.append({"service": "local_ride", "vehicle": vehicle, "per_car": per_car,
                    "hours": None, "km": 20, "minutes": RIDE_MINUTES, "starts": RIDE_STARTS,
                    "rupees": _round5(r.randint(*RIDE_BASE) * v * f),
                    "title": (f"{vehicle} cab ride within {c.name}, up to 20 km "
                              f"(per car, up to {per_car} travellers)")})
        for hours, km, base in RENTALS:
            out.append({"service": "local_rental", "vehicle": vehicle, "per_car": per_car,
                        "hours": hours, "km": km, "minutes": hours * 60,
                        "starts": RENTAL_STARTS,
                        "rupees": _round5(r.randint(*base) * v * f),
                        "title": (f"{vehicle} cab rental in {c.name}, {hours} hours / {km} km "
                                  f"(per car, up to {per_car} travellers)")})
    return tuple(out)


def local_rows(code: str, day: date) -> list[dict[str, Any]]:
    c = BY_CODE[code]
    rows = []
    for x in local_defs(code):
        tag = f"{x['vehicle'][:2].upper()}{'R' if x['hours'] is None else x['hours']}"
        pc = f"CL{tag}-{code}"
        for st in x["starts"]:
            r = _rng("CL", pc, day.isoformat(), st.strftime("%H%M"))
            start = _at(day, st, c)
            rows.append(_row(
                id=f"GL-{code}-{tag}-{day:%Y%m%d}-{st:%H%M}", kind="cab", product_code=pc,
                title=x["title"], city_code=code,
                starts_at=start, ends_at=start + timedelta(minutes=x["minutes"]),
                price_paise=x["rupees"] * 100, capacity_total=_capacity(r, 2, 8),
                attrs={"mode": "cab", "service": x["service"], "vehicle": x["vehicle"],
                       "max_per_unit": x["per_car"], "priced_per": "car",
                       "hours": x["hours"], "km_included": x["km"],
                       "duration_min": x["minutes"], "pickup": f"Your address in {c.name}",
                       "tz": c.tz, "source": SOURCE_TEXT},
            ))
    return rows


# --- ensure: called by the provider before it reads -------------------------------------


ROUTE_ROWS = {"train": ("GT", train_rows), "bus": ("GB", bus_rows), "cab": ("GC", cab_rows)}


def ensure_route(session: Session, kind: str, origin: str, destination: str,
                 days: list[date]) -> int:
    if origin not in BY_CODE or destination not in BY_CODE or origin == destination:
        return 0
    if why_not(kind, BY_CODE[origin], BY_CODE[destination]):
        return 0
    prefix, make = ROUTE_ROWS[kind]
    wanted = {f"{prefix}:{origin}:{destination}:{d.isoformat()}":
              (lambda d=d: make(origin, destination, d))
              for d in days if _horizon_ok(d)}
    return _ensure(session, wanted)


def ensure_local(session: Session, city: str, days: list[date]) -> int:
    if city not in BY_CODE:
        return 0
    wanted = {f"GL:{city}:{d.isoformat()}": (lambda d=d: local_rows(city, d))
              for d in days if _horizon_ok(d)}
    return _ensure(session, wanted)


def cars_needed(travellers: int, per_car: int) -> int:
    return math.ceil(travellers / max(1, per_car))


# --- estimates for destination_info (from memory, no database) -------------------------


def _hours_text(minutes: float) -> str:
    h = round(minutes / 30) / 2  # to the half hour
    return f"~{h:g} h"


def estimates(o: CityInfo, d: CityInfo) -> list[dict[str, Any]]:
    """What ground travel the sample data has from o to d, with the same fares and times the
    searches return (fares are fixed per service): the cheapest fare and the fastest time
    per mode, and door-to-door time (DOOR_EXTRA_HOURS)."""
    out = []
    trains = train_defs(o.code, d.code)
    if trains:
        cheap = min((c["rupees"], c["code"]) for t in trains for c in t["classes"])
        fast = min(t["minutes"] for t in trains)
        out.append({"mode": "train", "departures_a_day": len(trains),
                    "fastest": _hours_text(fast),
                    "door_to_door": _hours_text(fast + DOOR_EXTRA_HOURS["train"] * 60),
                    "from_per_person": f"₹{cheap[0]:,} ({cheap[1]})", "_paise": cheap[0] * 100,
                    "_minutes": fast + DOOR_EXTRA_HOURS["train"] * 60})
    buses = bus_defs(o.code, d.code)
    if buses:
        cheap_bus = min(buses, key=lambda b: b["rupees"])
        out.append({"mode": "bus", "departures_a_day": len(buses),
                    "fastest": _hours_text(buses[0]["minutes"]),
                    "door_to_door": _hours_text(buses[0]["minutes"]
                                                + DOOR_EXTRA_HOURS["bus"] * 60),
                    "from_per_person": f"₹{cheap_bus['rupees']:,} ({cheap_bus['type']})",
                    "_paise": cheap_bus["rupees"] * 100,
                    "_minutes": buses[0]["minutes"] + DOOR_EXTRA_HOURS["bus"] * 60})
    cabs = cab_defs(o.code, d.code)
    if cabs:
        sedan = cabs[0]
        out.append({"mode": "cab", "fastest": _hours_text(sedan["minutes"]),
                    "door_to_door": _hours_text(sedan["minutes"]),
                    "from_per_car": (f"₹{sedan['rupees']:,} per {sedan['vehicle'].lower()}, "
                                     f"up to {sedan['per_car']} travellers"),
                    "_paise": sedan["rupees"] * 100, "_minutes": sedan["minutes"]})
    return out


def estimates_text(o: CityInfo, d: CityInfo) -> str | None:
    parts = []
    for e in estimates(o, d):
        price = e.get("from_per_person", "")
        price = f"from {price} per person" if price else f"from {e['from_per_car']}"
        parts.append(f"{e['mode']} {e['door_to_door']} door to door, {price}")
    return ("By ground: " + "; ".join(parts) + ".") if parts else None
