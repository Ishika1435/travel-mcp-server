"""Sample-data cities and how callers may name them (D19, D49).

The 10 original Indian cities (LEGACY_CITIES) keep their exact records: the legacy seed's
routes, flight numbers and prices are computed from them. The other ~510 cities come from
data/places.csv, built once from OurAirports reference data by scripts/build_places.py.
Every place is real (name, country, airport, time zone); every flight, stay and activity
offered there is synthetic sample data.
"""

from __future__ import annotations

import csv
import difflib
import math
import unicodedata
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from receipts.errors import DomainError

TIER_RANK = {"hub": 0, "major": 1, "regional": 2}


@dataclass(frozen=True)
class CityInfo:
    code: str
    name: str
    state: str
    lat: float
    lon: float
    metro: bool
    aliases: tuple[str, ...] = ()
    country: str = "India"
    country_code: str = "IN"
    tz: str = "Asia/Kolkata"
    tier: str = "major"
    leisure: bool = False
    airports: tuple[str, ...] = ()

    @property
    def zone(self) -> ZoneInfo:
        return zone(self.tz)

    @property
    def label(self) -> str:
        """'Paris, France (CDG)': how a city is shown when its country may not be obvious."""
        return f"{self.name}, {self.country} ({self.code})"


@lru_cache(maxsize=None)
def zone(tz: str) -> ZoneInfo:
    return ZoneInfo(tz)


LEGACY_CITIES: tuple[CityInfo, ...] = (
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
LEGACY_CODES = frozenset(c.code for c in LEGACY_CITIES)
PLACES_CSV = Path(__file__).resolve().parents[1] / "data" / "places.csv"


def _load() -> tuple[CityInfo, ...]:
    legacy = {c.code: c for c in LEGACY_CITIES}
    out: list[CityInfo] = []
    with PLACES_CSV.open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            airports = tuple(r["airports"].split())
            if r["code"] in legacy:  # keep the legacy record; add tier and airports only
                c = legacy.pop(r["code"])
                out.append(replace(c, tier=r["tier"], leisure=r["leisure"] == "1",
                                   airports=airports))
                continue
            out.append(CityInfo(
                code=r["code"], name=r["name"], state=r["country"], lat=float(r["lat"]),
                lon=float(r["lon"]), metro=r["tier"] in ("hub", "major"),
                aliases=tuple(a for a in r["aliases"].split("|") if a),
                country=r["country"], country_code=r["country_code"], tz=r["tz"],
                tier=r["tier"], leisure=r["leisure"] == "1", airports=airports))
    out.extend(legacy.values())  # never lose a legacy city, even with an old CSV
    return tuple(sorted(out, key=lambda c: c.code))


CITIES: tuple[CityInfo, ...] = _load()
BY_CODE: dict[str, CityInfo] = {c.code: c for c in CITIES}
COUNTRIES: dict[str, list[CityInfo]] = {}
for _c in CITIES:
    COUNTRIES.setdefault(_c.country.lower(), []).append(_c)
COUNTRY_ALIASES = {
    "usa": "united states", "us": "united states", "america": "united states",
    "united states of america": "united states", "uk": "united kingdom",
    "england": "united kingdom", "britain": "united kingdom", "great britain": "united kingdom",
    "scotland": "united kingdom", "uae": "united arab emirates", "emirates": "united arab emirates",
    "holland": "netherlands", "the netherlands": "netherlands", "korea": "south korea",
    "south korea": "south korea", "russia": "russia", "turkiye": "turkey", "czechia": "czech republic",
    "vietnam": "vietnam", "viet nam": "vietnam",
}


def _norm(raw: str) -> str:
    text = unicodedata.normalize("NFKD", raw or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower().replace(",", " ").replace(".", " ").replace("'", "").replace("-", " ")
    return " ".join(text.split())


_LOOKUP: dict[str, list[CityInfo]] = {}


def _index(key: str, c: CityInfo) -> None:
    k = _norm(key)
    if k and c not in _LOOKUP.setdefault(k, []):
        _LOOKUP[k].append(c)


for _c in CITIES:
    for _key in (_c.code, _c.name, *_c.aliases, *_c.airports):
        _index(_key, _c)
    _index(f"{_c.name} {_c.country}", _c)
    _index(f"{_c.name} {_c.country_code}", _c)


def _country(key: str) -> str | None:
    k = COUNTRY_ALIASES.get(key, key)
    return k if k in COUNTRIES else None


def city_list() -> str:
    """The original ten, for wording that is about them (the legacy window)."""
    return ", ".join(f"{c.name} ({c.code})" for c in LEGACY_CITIES)


def coverage_text() -> str:
    """One line for the server instructions: which cities the sample data covers."""
    examples = "Delhi, Mumbai, London, Paris, Dubai, Singapore, Bangkok, Tokyo, New York, Sydney"
    return (f"{len(CITIES)} cities in {len(COUNTRIES)} countries (for example {examples}); "
            "ask destination_info for any city")


def _pick(matches: list[CityInfo], raw: str, role: str) -> CityInfo:
    if len(matches) == 1:
        return matches[0]
    best = min(TIER_RANK[c.tier] for c in matches)
    top = [c for c in matches if TIER_RANK[c.tier] == best]
    if len(top) == 1:  # "Barcelona" means Spain's, not Venezuela's
        return top[0]
    options = "; ".join(c.label for c in sorted(matches, key=lambda c: (TIER_RANK[c.tier], c.name)))
    raise DomainError(
        f"'{raw.strip()}' matches more than one {role}: {options}. Which one does the user mean?",
        [f"Ask the user, then search again with the city and country, e.g. "
         f"'{top[0].name}, {top[0].country}'", f"Or use the airport code, e.g. {top[0].code}"],
    )


def resolve_city(raw: str, role: str = "city") -> CityInfo:
    """Turn 'bombay', 'BOM', 'Mumbai' or 'Paris, France' into a city, or explain the problem
    with a useful next step: a clarification, the cities of a country, or close matches."""
    key = _norm(raw)
    if not key:
        raise DomainError(
            f"The {role} is missing. Give a city name such as Delhi, London or Singapore.",
            ["Ask the user which city they mean", "Use a city name or an airport code"],
        )
    words = key.split()
    tries = [key]
    # "Paris France", "Mumbai India": the last word(s) may be the country.
    for n in (3, 2, 1):
        if len(words) > n and _country(" ".join(words[-n:])):
            tries.append(" ".join(words[:-n]))
    tries.append(" ".join(w for w in words if w not in ("airport", "international", "intl",
                                                       "city", "town")))
    tries.append(words[0])  # "goa airport", "delhi ncr"
    country_filter = None
    for n in (3, 2, 1):
        if len(words) > n:
            country_filter = _country(" ".join(words[-n:])) or country_filter
    for t in tries:
        matches = _LOOKUP.get(t)
        if matches:
            if country_filter:
                matches = [c for c in matches if c.country.lower() == country_filter] or matches
            return _pick(matches, raw, role)

    country = _country(key)
    if country:
        cities = sorted(COUNTRIES[country], key=lambda c: (TIER_RANK[c.tier], c.name))
        shown = ", ".join(f"{c.name} ({c.code})" for c in cities[:6])
        more = f" and {len(cities) - 6} more" if len(cities) > 6 else ""
        raise DomainError(
            f"'{raw.strip()}' is a country, not a city. Sample-data cities there: {shown}{more}.",
            [f"Ask the user which city in {cities[0].country} they mean",
             f"Call destination_info('{cities[0].name}') for an overview"],
        )
    close = difflib.get_close_matches(key, list(_LOOKUP), n=6, cutoff=0.75)
    names: list[CityInfo] = []
    for k in close:
        for c in _LOOKUP[k]:
            if c not in names:
                names.append(c)
    guess = ""
    if names:
        guess = f". Did you mean {names[0].name}? ({names[0].country}, {names[0].code})"
        if len(names) > 1:
            guess += " Also close: " + "; ".join(c.label for c in names[1:3]) + "."
    raise DomainError(
        f"I don't have {role} '{raw.strip()}' in the sample data"
        + (guess if guess else
           f", which covers {len(CITIES)} cities in {len(COUNTRIES)} countries."),
        ([f"Did you mean {names[0].name}? Ask the user to confirm"] if names else
         ["Ask the user for the nearest larger city or its airport code"])
        + ["Pick the nearest listed city and search again"],
    )


def distance_km(a: CityInfo, b: CityInfo) -> float:
    r = 6371.0
    p1, p2 = math.radians(a.lat), math.radians(b.lat)
    dp, dl = p2 - p1, math.radians(b.lon - a.lon)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def nearby(city: CityInfo, n: int = 5, max_km: float = 800) -> list[tuple[CityInfo, float]]:
    """The n closest other sample-data cities within max_km."""
    near = sorted(((c, distance_km(city, c)) for c in CITIES if c.code != city.code),
                  key=lambda x: x[1])
    return [(c, d) for c, d in near if d <= max_km][:n]


def routes() -> list[tuple[CityInfo, CityInfo]]:
    """The legacy seed's directed routes, unchanged (D19): every metro pair among the original
    ten, and each leisure city to and from DEL, BOM and BLR. Global routes are in routes.py."""
    legacy = {c.code: c for c in LEGACY_CITIES}
    out: list[tuple[CityInfo, CityInfo]] = []
    metros = [c for c in LEGACY_CITIES if c.metro]
    for a in metros:
        for b in metros:
            if a.code != b.code:
                out.append((a, b))
    hubs = [legacy["DEL"], legacy["BOM"], legacy["BLR"]]
    for leisure in (c for c in LEGACY_CITIES if not c.metro):
        for hub in hubs:
            out.append((hub, leisure))
            out.append((leisure, hub))
    return sorted(out, key=lambda r: (r[0].code, r[1].code))
