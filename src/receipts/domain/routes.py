"""The sample-data route network (D49): which city pairs have direct flights.

Pure Python, built once in memory: no database query per city. Rules, all deterministic:
- Among the original ten Indian cities, exactly the legacy seed's 54 routes (D19).
- Every hub to every other hub.
- Every city to the hubs of its own country, and to its two nearest foreign hubs.
- Major to major within 3,000 km; any city to a major city of its own country within 1,500 km.
- Never under 150 km.
Routes are symmetric outside the legacy ten, which are symmetric too.
"""

from __future__ import annotations

from functools import lru_cache

from receipts.domain.cities import (
    BY_CODE, CITIES, LEGACY_CODES, TIER_RANK, CityInfo, distance_km, routes as legacy_routes,
)

MIN_KM = 150


def _pairs_for(a: CityInfo, hubs: list[CityInfo]) -> set[tuple[str, str]]:
    out: set[tuple[str, str]] = set()
    foreign = sorted((h for h in hubs if h.country_code != a.country_code),
                     key=lambda h: distance_km(a, h))
    for h in hubs:
        if h.country_code == a.country_code:
            out.add((a.code, h.code))
    for h in foreign[:2]:
        out.add((a.code, h.code))
    return out


@lru_cache(maxsize=1)
def network() -> frozenset[tuple[str, str]]:
    pairs: set[tuple[str, str]] = set()
    hubs = [c for c in CITIES if c.tier == "hub"]
    majors = [c for c in CITIES if c.tier == "major"]
    for a in CITIES:
        pairs |= _pairs_for(a, hubs)
    for i, a in enumerate(hubs):
        for b in hubs[i + 1:]:
            pairs.add((a.code, b.code))
    for i, a in enumerate(majors):
        for b in majors[i + 1:]:
            if distance_km(a, b) <= 3000:
                pairs.add((a.code, b.code))
    for a in CITIES:
        for b in majors:
            if a.country_code == b.country_code and distance_km(a, b) <= 1500:
                pairs.add((a.code, b.code))
    out: set[tuple[str, str]] = set()
    for a, b in pairs:
        if a == b or (a in LEGACY_CODES and b in LEGACY_CODES):
            continue
        if distance_km(BY_CODE[a], BY_CODE[b]) < MIN_KM:
            continue
        out.add((a, b))
        out.add((b, a))
    out |= {(o.code, d.code) for o, d in legacy_routes()}
    return frozenset(out)


@lru_cache(maxsize=1)
def _by_origin() -> dict[str, tuple[str, ...]]:
    acc: dict[str, list[str]] = {}
    for o, d in network():
        acc.setdefault(o, []).append(d)
    return {o: tuple(sorted(ds)) for o, ds in acc.items()}


def has_route(origin: str, destination: str) -> bool:
    return (origin, destination) in network()


def destinations_from(origin: str) -> tuple[str, ...]:
    return _by_origin().get(origin, ())


def connections(origin: str, destination: str, n: int = 2) -> list[CityInfo]:
    """Cities with a direct flight from the origin and a direct flight on to the
    destination: hubs first, then the shortest total distance."""
    o, d = BY_CODE[origin], BY_CODE[destination]
    via = [BY_CODE[c] for c in destinations_from(origin)
           if c != destination and has_route(c, destination)]
    via.sort(key=lambda h: (TIER_RANK[h.tier], distance_km(o, h) + distance_km(h, d), h.code))
    return via[:n]


def paths(origin: str, destination: str, n: int = 2) -> list[list[CityInfo]]:
    """Up to n ways to get there: one stop if any exists, otherwise two stops through hubs.
    Each path lists the stop cities only."""
    one = connections(origin, destination, n)
    if one:
        return [[h] for h in one]
    o, d = BY_CODE[origin], BY_CODE[destination]
    out: list[tuple[float, list[CityInfo]]] = []
    for a in destinations_from(origin):
        ha = BY_CODE[a]
        if ha.tier != "hub":
            continue
        for b in destinations_from(a):
            hb = BY_CODE[b]
            if b in (origin, destination) or not has_route(b, destination):
                continue
            km = distance_km(o, ha) + distance_km(ha, hb) + distance_km(hb, d)
            out.append((km, [ha, hb]))
    out.sort(key=lambda x: (x[0], x[1][0].code, x[1][1].code))
    return [p for _, p in out[:n]]
