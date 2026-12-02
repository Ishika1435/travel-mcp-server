"""The 10 sample-data cities and how callers may name them (D19)."""

from __future__ import annotations

import difflib
import math
from dataclasses import dataclass

from receipts.errors import DomainError


@dataclass(frozen=True)
class CityInfo:
    code: str
    name: str
    state: str
    lat: float
    lon: float
    metro: bool
    aliases: tuple[str, ...] = ()


CITIES: tuple[CityInfo, ...] = (
    CityInfo("DEL", "Delhi", "Delhi", 28.5562, 77.1000, True, ("new delhi", "ncr", "dilli")),
    CityInfo("BOM", "Mumbai", "Maharashtra", 19.0896, 72.8656, True, ("bombay",)),
    CityInfo("BLR", "Bengaluru", "Karnataka", 13.1986, 77.7066, True, ("bangalore",)),
    CityInfo("MAA", "Chennai", "Tamil Nadu", 12.9941, 80.1709, True, ("madras",)),
    CityInfo("CCU", "Kolkata", "West Bengal", 22.6547, 88.4467, True, ("calcutta",)),
    CityInfo("HYD", "Hyderabad", "Telangana", 17.2403, 78.4294, True, ("secunderabad",)),
    CityInfo("GOI", "Goa", "Goa", 15.3800, 73.8314, False, ("panaji", "panjim", "dabolim")),
    CityInfo("JAI", "Jaipur", "Rajasthan", 26.8242, 75.8122, False, ("pink city",)),
    CityInfo("COK", "Kochi", "Kerala", 10.1520, 76.4019, False, ("cochin", "ernakulam")),
    CityInfo("VNS", "Varanasi", "Uttar Pradesh", 25.4524, 82.8593, False, ("benares", "banaras", "kashi")),
)

BY_CODE: dict[str, CityInfo] = {c.code: c for c in CITIES}

_LOOKUP: dict[str, CityInfo] = {}
for _c in CITIES:
    for _key in (_c.code, _c.name, *_c.aliases):
        _LOOKUP[_key.lower()] = _c


def city_list() -> str:
    return ", ".join(f"{c.name} ({c.code})" for c in CITIES)


def resolve_city(raw: str, role: str = "city") -> CityInfo:
    """Turn 'bombay', 'BOM' or 'Mumbai' into the Mumbai record, or explain the problem."""
    key = " ".join((raw or "").strip().lower().replace(",", " ").split())
    if not key:
        raise DomainError(
            f"The {role} is missing. Give a city name such as Delhi or Goa.",
            [f"Sample data covers: {city_list()}", "Ask the user which city they mean"],
        )
    # Accept "Mumbai, India" / "Goa airport" style inputs.
    for candidate in (key, key.removesuffix(" india").strip(), key.split(" ")[0]):
        if candidate in _LOOKUP:
            return _LOOKUP[candidate]
    close = difflib.get_close_matches(key, list(_LOOKUP), n=1, cutoff=0.75)
    first = (
        f"Did you mean {_LOOKUP[close[0]].name}?"
        if close
        else "Ask the user to pick one of the listed cities"
    )
    guess = f" Did you mean {_LOOKUP[close[0]].name}?" if close else ""
    raise DomainError(
        f"I don't have {role} '{raw.strip()}' in the sample data.{guess} "
        f"It covers 10 Indian cities: {city_list()}.",
        [first, "Pick the nearest listed city and search again"],
    )


def distance_km(a: CityInfo, b: CityInfo) -> float:
    r = 6371.0
    p1, p2 = math.radians(a.lat), math.radians(b.lat)
    dp, dl = p2 - p1, math.radians(b.lon - a.lon)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def routes() -> list[tuple[CityInfo, CityInfo]]:
    """Directed flight routes: every metro pair, and each leisure city to/from DEL, BOM, BLR."""
    out: list[tuple[CityInfo, CityInfo]] = []
    metros = [c for c in CITIES if c.metro]
    for a in metros:
        for b in metros:
            if a.code != b.code:
                out.append((a, b))
    hubs = [BY_CODE["DEL"], BY_CODE["BOM"], BY_CODE["BLR"]]
    for leisure in (c for c in CITIES if not c.metro):
        for hub in hubs:
            out.append((hub, leisure))
            out.append((leisure, hub))
    return sorted(out, key=lambda r: (r[0].code, r[1].code))
