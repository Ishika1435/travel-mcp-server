"""Deterministic synthetic inventory (D8, D16, D18). All of it is sample data.

`generate()` is pure: the same SEED always gives byte-identical rows, because every row
draws from its own random.Random(f"{SEED}:{key}") rather than one shared stream.
`seed_if_needed()` loads it into Postgres unless the stored checksum already matches.

Airline and hotel names are fictional on purpose (D19).
"""

from __future__ import annotations

import hashlib
import json
import logging
import random
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Any

from pathlib import Path

from sqlalchemy import delete, func, insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from receipts.config import IST, WINDOW_END, WINDOW_START
from receipts.domain.cities import (
    CITIES, LEGACY_CITIES, PLACES_CSV, CityInfo, distance_km, routes,
)
from receipts.models import (
    Booking, City, Inventory, InventoryScope, Quote, QuoteLine, SeedMeta,
)

log = logging.getLogger("receipts.seed")

SEED = 20261201
SEED_VERSION = "s2-2026-11-30"
SCARCE_RATE = 0.05

AIRLINES = (
    ("SA", "Saffron Air"),
    ("MW", "Monsoon Airways"),
    ("DS", "Deccan Skylines"),
    ("IJ", "Indus Jet"),
)
DEPARTURE_SLOTS = (
    time(6, 0), time(7, 15), time(8, 40), time(10, 5), time(11, 30), time(13, 10),
    time(14, 45), time(16, 20), time(17, 55), time(19, 30), time(21, 5), time(22, 30),
)

HOTEL_TIERS = (
    # tier, name suffix, nightly base range (rupees), rating range, breakfast
    ("budget", "Inn", (1600, 2600), (3.4, 3.9), False),
    ("value", "Residency", (2400, 3600), (3.7, 4.1), True),
    ("mid", "Suites", (3800, 6000), (3.9, 4.4), True),
    ("upscale", "Grand", (6500, 10000), (4.2, 4.7), True),
    ("luxury", "Palace", (11000, 18000), (4.5, 4.9), True),
)
HOTEL_PREFIXES = (
    "Banyan", "Lotus", "Marigold", "Peacock", "Sandalwood", "Jasmine", "Teakwood",
    "Coral", "Neem", "Tamarind", "Champak", "Kesar", "Mango Grove", "Ashoka Tree",
)
AMENITIES = ("wifi", "air conditioning", "pool", "gym", "airport shuttle", "spa", "restaurant")
AREAS = {
    "DEL": ("Connaught Place", "Aerocity", "Hauz Khas"),
    "BOM": ("Colaba", "Bandra", "Andheri East"),
    "BLR": ("MG Road", "Indiranagar", "Whitefield"),
    "MAA": ("T. Nagar", "Nungambakkam", "ECR Beach Road"),
    "CCU": ("Park Street", "Salt Lake", "New Town"),
    "HYD": ("Banjara Hills", "HITEC City", "Begumpet"),
    "GOI": ("Calangute", "Panaji", "Palolem"),
    "JAI": ("C-Scheme", "Amer Road", "MI Road"),
    "COK": ("Fort Kochi", "Marine Drive", "Kakkanad"),
    "VNS": ("Assi Ghat", "Dashashwamedh", "Cantonment"),
}

# name, category, duration (min), base price (rupees), start times, closed weekday (0=Mon)
ACTIVITIES: dict[str, tuple[tuple[str, str, int, int, tuple[time, ...], int | None], ...]] = {
    "DEL": (
        ("Old Delhi food walk", "food", 180, 1800, (time(9, 0), time(17, 0)), None),
        ("Qutub Minar and Mehrauli heritage walk", "heritage", 150, 1200, (time(8, 0),), None),
        ("Humayun's Tomb sunrise visit", "heritage", 120, 900, (time(6, 30),), None),
        ("Lodhi Garden cycling tour", "nature", 120, 1400, (time(7, 0),), 0),
    ),
    "BOM": (
        ("Elephanta Caves ferry trip", "heritage", 300, 2200, (time(9, 0),), 0),
        ("Mumbai street food crawl", "food", 180, 1900, (time(18, 0),), None),
        ("Dharavi enterprise walk", "culture", 150, 1100, (time(10, 0), time(14, 0)), 6),
        ("Sunset sail off Gateway of India", "nature", 90, 3200, (time(17, 0),), None),
    ),
    "BLR": (
        ("Bengaluru craft brewery trail", "food", 180, 2500, (time(18, 30),), None),
        ("Lalbagh botanical walk", "nature", 120, 700, (time(7, 0),), None),
        ("Nandi Hills sunrise drive", "adventure", 300, 2400, (time(4, 30),), None),
        ("Bangalore Palace audio tour", "heritage", 90, 800, (time(10, 0), time(14, 0)), None),
    ),
    "MAA": (
        ("Mylapore temple and market walk", "culture", 150, 1000, (time(7, 0),), None),
        ("Mahabalipuram shore temples day trip", "heritage", 420, 2800, (time(8, 0),), None),
        ("Chennai filter coffee and tiffin trail", "food", 150, 1300, (time(8, 0),), None),
        ("Kalakshetra Bharatanatyam evening", "culture", 120, 1500, (time(18, 0),), 6),
    ),
    "CCU": (
        ("Kumartuli potters' quarter walk", "culture", 120, 900, (time(9, 0),), None),
        ("Hooghly river heritage cruise", "nature", 120, 1600, (time(16, 30),), None),
        ("Kolkata sweets and street food tour", "food", 180, 1500, (time(17, 0),), None),
        ("Victoria Memorial guided visit", "heritage", 90, 700, (time(10, 0), time(15, 0)), 0),
    ),
    "HYD": (
        ("Charminar and Laad Bazaar walk", "heritage", 150, 1000, (time(9, 0),), None),
        ("Hyderabadi biryani cooking class", "food", 180, 2600, (time(11, 0),), None),
        ("Golconda Fort sound and light show", "heritage", 75, 600, (time(18, 30),), None),
        ("Hussain Sagar sunset boat ride", "nature", 60, 500, (time(17, 0),), None),
    ),
    "GOI": (
        ("Dudhsagar waterfall jeep safari", "adventure", 480, 3500, (time(7, 30),), None),
        ("Old Goa churches heritage walk", "heritage", 150, 1100, (time(9, 0),), None),
        ("Spice plantation lunch tour", "food", 240, 1900, (time(10, 0),), None),
        ("Grande Island snorkelling trip", "adventure", 360, 3200, (time(8, 30),), None),
    ),
    "JAI": (
        ("Amer Fort morning tour", "heritage", 180, 1500, (time(8, 0),), None),
        ("Block-printing workshop in Sanganer", "culture", 180, 1700, (time(10, 30),), 6),
        ("Hot-air balloon over the Aravallis", "adventure", 180, 14500, (time(6, 0),), None),
        ("Jaipur bazaar and food walk", "food", 150, 1200, (time(17, 0),), None),
    ),
    "COK": (
        ("Alleppey backwater houseboat day cruise", "nature", 420, 4200, (time(9, 0),), None),
        ("Kathakali performance and make-up session", "culture", 120, 900, (time(17, 0),), None),
        ("Fort Kochi heritage cycle tour", "heritage", 150, 1100, (time(7, 0),), None),
        ("Kerala sadya cooking class", "food", 180, 2200, (time(11, 0),), None),
    ),
    "VNS": (
        ("Ganga Aarti evening boat ride", "culture", 120, 1200, (time(17, 30),), None),
        ("Sunrise boat ride along the ghats", "nature", 120, 1000, (time(5, 45),), None),
        ("Sarnath half-day tour", "heritage", 240, 1800, (time(9, 0),), 4),
        ("Banarasi silk weaving visit", "culture", 120, 800, (time(11, 0),), None),
    ),
}

# Columns that never change after seeding. capacity_left is excluded so the stored
# checksum keeps describing the seed even after bookings move capacity.
FINGERPRINT_FIELDS = (
    "id", "kind", "provider", "product_code", "title", "city_code", "origin_code",
    "starts_at", "ends_at", "price_paise", "capacity_total", "rating", "attrs",
)


def _rng(*parts: object) -> random.Random:
    return random.Random(":".join([str(SEED), *map(str, parts)]))


def _days(start: date, end_inclusive: date) -> list[date]:
    return [start + timedelta(days=i) for i in range((end_inclusive - start).days + 1)]


def _at(day: date, t: time) -> datetime:
    return datetime.combine(day, t, tzinfo=IST)


def season_factor(day: date, city: str) -> float:
    f = 1.0
    if date(2026, 12, 20) <= day <= date(2027, 1, 5):  # Christmas and New Year peak
        f *= 1.6 if city == "GOI" else 1.35
    elif date(2027, 1, 23) <= day <= date(2027, 1, 26):  # Republic Day long weekend
        f *= 1.15
    elif date(2027, 3, 20) <= day <= date(2027, 3, 23) and city in ("VNS", "JAI"):  # Holi
        f *= 1.3
    if day.weekday() >= 4:  # Fri, Sat, Sun
        f *= 1.1
    return f


def _capacity(r: random.Random, low: int, high: int) -> int:
    return r.randint(1, 2) if r.random() < SCARCE_RATE else r.randint(low, high)


def _row(**kw: Any) -> dict[str, Any]:
    kw.setdefault("provider", "synthetic")
    kw.setdefault("origin_code", None)
    kw.setdefault("rating", None)
    kw["capacity_left"] = kw["capacity_total"]
    return kw


def legacy_flight_defs() -> list[dict[str, Any]]:
    """One entry per scheduled legacy flight (route, slot, airline, number)."""
    defs: list[dict[str, Any]] = []
    for idx, (o, d) in enumerate(routes()):
        km = distance_km(o, d)
        duration = int(round((35 + km / 12.5) / 5) * 5)
        base = 1500 + km * 4.0
        r_route = _rng("route", o.code, d.code)
        n_slots = 4 if (o.metro and d.metro) else 2
        slots = sorted(r_route.sample(DEPARTURE_SLOTS, n_slots))
        for s_idx, dep in enumerate(slots):
            code, airline = AIRLINES[r_route.randrange(len(AIRLINES))]
            defs.append({"o": o, "d": d, "duration": duration, "base": base, "dep": dep,
                         "airline": airline, "flight_no": f"{code}{100 + idx * 8 + s_idx}",
                         "odd_hour": dep.hour < 7 or dep.hour >= 21})
    return defs


def legacy_flight_row(fd: dict[str, Any], day: date, provider: str = "synthetic") -> dict[str, Any]:
    flight_no, d = fd["flight_no"], fd["d"]
    r = _rng("F", flight_no, day.isoformat())
    fare = fd["base"] * season_factor(day, d.code) * r.uniform(0.85, 1.3)
    fare *= 0.9 if fd["odd_hour"] else 1.0
    rupees = max(1499, int(round(fare)))
    start = _at(day, fd["dep"])
    return _row(
        id=f"FL-{flight_no}-{day:%Y%m%d}",
        kind="flight",
        provider=provider,
        product_code=flight_no,
        title=f"{fd['airline']} {flight_no}",
        city_code=d.code,
        origin_code=fd["o"].code,
        starts_at=start,
        ends_at=start + timedelta(minutes=fd["duration"]),
        price_paise=rupees * 100,
        capacity_total=_capacity(r, 18, 60),
        attrs={
            "airline": fd["airline"],
            "flight_no": flight_no,
            "duration_min": fd["duration"],
            "stops": 0,
            "cabin": "economy",
            "checked_bag_kg": 15,
        },
    )


def _flights() -> list[dict[str, Any]]:
    days = _days(WINDOW_START, WINDOW_END)
    return [legacy_flight_row(fd, day) for fd in legacy_flight_defs() for day in days]


def _hotels(city: CityInfo) -> list[dict[str, Any]]:
    r = _rng("hotels", city.code)
    prefixes = r.sample(HOTEL_PREFIXES, len(HOTEL_TIERS))
    hotels = []
    for n, ((tier, suffix, (lo, hi), (rlo, rhi), breakfast), prefix) in enumerate(
        zip(HOTEL_TIERS, prefixes), start=1
    ):
        hr = _rng("hotel", city.code, n)
        hotels.append({
            "n": n,
            "name": f"{prefix} {suffix} {city.name}",
            "tier": tier,
            "base": hr.randint(lo, hi),
            "rating": Decimal(str(round(hr.uniform(rlo, rhi), 1))),
            "area": hr.choice(AREAS[city.code]),
            "amenities": sorted(hr.sample(AMENITIES, 2 + n)),
            "breakfast": breakfast,
        })
    return hotels


def legacy_stay_row(city: CityInfo, h: dict[str, Any], night: date,
                    provider: str = "synthetic") -> dict[str, Any]:
    code = f"{city.code}-H{h['n']}"
    r = _rng("S", code, night.isoformat())
    rupees = int(round(h["base"] * season_factor(night, city.code) * r.uniform(0.92, 1.12)))
    return _row(
        id=f"ST-{code}-{night:%Y%m%d}",
        kind="stay",
        provider=provider,
        product_code=code,
        title=h["name"],
        city_code=city.code,
        starts_at=_at(night, time(14, 0)),
        ends_at=_at(night + timedelta(days=1), time(11, 0)),
        price_paise=rupees * 100,
        capacity_total=_capacity(r, 4, 12),
        rating=h["rating"],
        attrs={
            "hotel": h["name"],
            "tier": h["tier"],
            "area": h["area"],
            "amenities": h["amenities"],
            "breakfast_included": h["breakfast"],
            "room_type": "double room",
            "max_guests_per_room": 2,
        },
    )


def _stays() -> list[dict[str, Any]]:
    nights = _days(WINDOW_START, WINDOW_END - timedelta(days=1))  # check-out up to WINDOW_END
    return [legacy_stay_row(city, h, night)
            for city in LEGACY_CITIES for h in _hotels(city) for night in nights]


def legacy_activity_rows(city: CityInfo, day: date,
                         provider: str = "synthetic") -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for n, (name, category, minutes, base, starts, closed) in enumerate(
        ACTIVITIES[city.code], start=1
    ):
        code = f"{city.code}-A{n}"
        if closed is not None and day.weekday() == closed:
            continue
        rating = Decimal(str(round(_rng("A-rating", code).uniform(4.0, 4.9), 1)))
        for st in starts:
            r = _rng("A", code, day.isoformat(), st.strftime("%H%M"))
            rupees = int(round(base * season_factor(day, city.code) * r.uniform(0.95, 1.1)))
            start = _at(day, st)
            rows.append(_row(
                id=f"AC-{code}-{day:%Y%m%d}-{st:%H%M}",
                kind="activity",
                provider=provider,
                product_code=code,
                title=name,
                city_code=city.code,
                starts_at=start,
                ends_at=start + timedelta(minutes=minutes),
                price_paise=rupees * 100,
                capacity_total=_capacity(r, 10, 30),
                rating=rating,
                attrs={
                    "category": category,
                    "duration_min": minutes,
                    "meeting_point": f"{city.name} city centre (details on booking)",
                },
            ))
    return rows


def _activities() -> list[dict[str, Any]]:
    days = _days(WINDOW_START, WINDOW_END)
    return [row for city in LEGACY_CITIES for day in days
            for row in legacy_activity_rows(city, day)]


def generate() -> list[dict[str, Any]]:
    rows = _flights() + _stays() + _activities()
    rows.sort(key=lambda r: r["id"])
    return rows


def _canon(v: Any) -> Any:
    if isinstance(v, datetime):
        return v.astimezone(timezone.utc).isoformat()
    if isinstance(v, Decimal):
        return str(v)
    return v


def fingerprint(row: dict[str, Any]) -> str:
    return json.dumps(
        {k: _canon(row[k]) for k in FINGERPRINT_FIELDS},
        sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    )


def checksum(rows: list[dict[str, Any]]) -> str:
    h = hashlib.sha256()
    for row in sorted(rows, key=lambda r: r["id"]):
        h.update(fingerprint(row).encode())
        h.update(b"\n")
    return h.hexdigest()


def db_checksum(session: Session) -> str:
    """Checksum of the legacy seed rows actually in the inventory table. Rows generated
    on demand (provider 'synthetic-g', D49) are not part of the seed."""
    cols = [getattr(Inventory, f) for f in FINGERPRINT_FIELDS]
    result = session.execute(select(*cols).where(Inventory.provider == "synthetic")
                             .order_by(Inventory.id))
    return checksum([dict(r._mapping) for r in result])


def _set_meta(session: Session, key: str, value: str) -> None:
    existing = session.get(SeedMeta, key)
    if existing:
        existing.value = value
        existing.updated_at = func.now()
    else:
        session.add(SeedMeta(key=key, value=value))


def _source_tag() -> str:
    """A fingerprint of the code and data the seed is built from. When it matches the
    stored one, startup skips regenerating ~31.5k rows just to compare checksums (D48)."""
    h = hashlib.sha256(Path(__file__).read_bytes())
    h.update(repr(LEGACY_CITIES).encode())
    h.update(SEED_VERSION.encode())
    return h.hexdigest()


def _places_tag() -> str:
    return hashlib.sha256(PLACES_CSV.read_bytes() + repr(LEGACY_CITIES).encode()).hexdigest()


def _city_row(c: CityInfo) -> dict[str, Any]:
    return {"code": c.code, "name": c.name, "state": c.state, "lat": c.lat, "lon": c.lon,
            "country": c.country, "country_code": c.country_code, "tz": c.tz, "tier": c.tier}


def sync_cities(session: Session, force: bool = False) -> bool:
    """Upsert every city in places.csv (D49). Cities are never deleted: inventory and
    trips point at them. Skipped when the stored places tag already matches."""
    tag = _places_tag()
    meta = session.get(SeedMeta, "places_tag")
    if not force and meta is not None and meta.value == tag:
        return False
    stmt = pg_insert(City).values([_city_row(c) for c in CITIES])
    cols = ("name", "state", "lat", "lon", "country", "country_code", "tz", "tier")
    session.execute(stmt.on_conflict_do_update(
        index_elements=[City.code], set_={k: stmt.excluded[k] for k in cols}))
    _set_meta(session, "places_tag", tag)
    session.flush()
    return True


def load(session: Session, rows: list[dict[str, Any]]) -> None:
    """Replace the inventory with `rows`; upsert cities. Callers make sure no bookings exist.
    Generated inventory goes too: it is regenerated, identically, on the next search."""
    session.execute(delete(QuoteLine))
    session.execute(delete(Quote))
    session.execute(delete(Inventory))
    session.execute(delete(InventoryScope))
    sync_cities(session, force=True)
    for i in range(0, len(rows), 2000):
        session.execute(insert(Inventory), rows[i:i + 2000])
    _set_meta(session, "inventory_checksum", checksum(rows))
    _set_meta(session, "seed_version", SEED_VERSION)
    _set_meta(session, "row_count", str(len(rows)))
    _set_meta(session, "seed_source", _source_tag())
    session.flush()


def seed_if_needed(session: Session) -> dict[str, Any]:
    sync_cities(session)
    source = session.get(SeedMeta, "seed_source")
    meta = session.get(SeedMeta, "inventory_checksum")
    if source is not None and meta is not None and source.value == _source_tag():
        count = session.get(SeedMeta, "row_count")
        return {"action": "skipped", "rows": int(count.value) if count else 0,
                "checksum": meta.value, "fast": True}
    rows = generate()
    want = checksum(rows)
    if meta is not None and meta.value == want:
        _set_meta(session, "seed_source", _source_tag())
        return {"action": "skipped", "rows": len(rows), "checksum": want}
    if session.scalar(select(func.count()).select_from(Booking)):
        log.warning("seed changed but bookings exist; keeping current inventory. "
                    "Run `python -m receipts.reseed --yes` to replace everything.")
        return {"action": "kept_existing", "rows": len(rows), "checksum": want}
    load(session, rows)
    return {"action": "seeded", "rows": len(rows), "checksum": want}


def summary(rows: list[dict[str, Any]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in rows:
        out[r["kind"]] = out.get(r["kind"], 0) + 1
        if r["capacity_total"] <= 2:
            out["scarce"] = out.get("scarce", 0) + 1
    return out


if __name__ == "__main__":
    from receipts.db import session_scope

    logging.basicConfig(level=logging.INFO)
    with session_scope() as s:
        print(seed_if_needed(s))
