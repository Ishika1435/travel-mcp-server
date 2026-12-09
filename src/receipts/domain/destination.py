"""destination_info (D52): an overview of one city, answered from memory, no database.

Reference facts (country, airports, time zone, distances) come from places.csv, built from
OurAirports. What can be booked there (property types, tours, transfers, routes) describes
the synthetic sample inventory, and says so.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from receipts import seed
from receipts.domain import generate, ground, routes
from receipts.domain.cities import BY_CODE, LEGACY_CODES, TIER_RANK, CityInfo, distance_km, nearby, resolve_city

TIER_TEXT = {"hub": "major international hub", "major": "major city", "regional": "regional city"}


def _activities(c: CityInfo) -> list[dict[str, Any]]:
    if c.code in LEGACY_CODES:
        acts = [{"name": a[0], "category": a[1], "duration_min": a[2]}
                for a in seed.ACTIVITIES[c.code]]
    else:
        acts = [{"name": t[1].format(c=c.name), "category": t[2], "duration_min": t[3]}
                for _, t in generate.activity_defs(c.code)]
    return acts


def _stay_types(c: CityInfo) -> list[str]:
    types = {p["type"] for p in generate.property_defs(c.code)}
    if c.code in LEGACY_CODES:
        types.add("hotel")
    return sorted(types)


ROAD_KMH = 60           # door to door by road or rail, conservative
FLIGHT_KMH = 750
AIRPORT_HOURS = 2.5     # getting to the airport, check-in, security, landing to the city
FITS = ((2.5, "day trip", 2), (5.0, "1-2 nights", 3), (99.0, "2+ nights", 5))


def _travel(c: CityInfo, n: CityInfo, km: float) -> tuple[str, float] | None:
    """The quicker practical way from c to n and its rough door-to-door hours."""
    ways = []
    if km <= 700:
        ways.append(("by road or rail", km / ROAD_KMH + 0.25))
    if km >= 150 and routes.has_route(c.code, n.code):
        ways.append(("direct flight", km / FLIGHT_KMH + 0.5 + AIRPORT_HOURS))
    if not ways:
        return None
    how, hours = min(ways, key=lambda w: w[1])
    return how, round(hours * 2) / 2  # to the half hour


def recommendations(c: CityInfo, nights: int | None = None, n: int = 5) -> list[dict[str, Any]]:
    """Places worth adding to a trip to c, ranked by how practical they are: travel time,
    what there is to see (curated real attractions first) and, if given, the trip length.
    A 2-night trip only gets day trips; 3-4 nights also overnight trips; 5+ everything."""
    from receipts.domain import attractions

    picks = []
    for other, km in nearby(c, 60, 1500):
        way = _travel(c, other, km)
        if way is None:
            continue
        how, hours = way
        fit, min_nights = next((label, need) for limit, label, need in FITS if hours <= limit)
        if nights is not None and nights < min_nights:
            continue
        known = attractions.known(other.code) or other.code in LEGACY_CODES
        score = TIER_RANK[other.tier] + 0.35 * hours - (1.5 if known else 0) \
            - (0.5 if other.leisure else 0)
        why = (attractions.tours(other.code)[0][0] if attractions.known(other.code)
               else seed.ACTIVITIES[other.code][0][0] if other.code in LEGACY_CODES
               else TIER_TEXT[other.tier])
        picks.append((score, {"city": other.name, "code": other.code, "country": other.country,
                              "km": int(round(km)), "how": how, "about_hours": hours,
                              "fits": fit, "highlight": why}))
    picks.sort(key=lambda p: p[0])
    return [p for _, p in picks[:n]]


def info(city: str, now: datetime, from_city: str | None = None,
         nights: int | None = None) -> dict[str, Any]:
    c = resolve_city(city)
    if nights is not None:
        from receipts.domain.formatting import check_count

        nights = check_count(nights, "nights", 1, 30)
    local_now = now.astimezone(c.zone)
    offset = local_now.utcoffset()
    mins = int(offset.total_seconds() // 60) if offset is not None else 0
    sign = "+" if mins >= 0 else "-"
    utc = f"UTC{sign}{abs(mins) // 60}" + (f":{abs(mins) % 60:02d}" if mins % 60 else "")
    near = [{"city": n.name, "code": n.code, "country": n.country, "km": int(round(km)),
             "direct_flight": routes.has_route(c.code, n.code)}
            for n, km in nearby(c, 5, 800)]
    direct = [BY_CODE[d] for d in routes.destinations_from(c.code)]
    direct.sort(key=lambda d: (TIER_RANK[d.tier], distance_km(c, d)))
    out: dict[str, Any] = {
        "ok": True,
        "city": c.name, "code": c.code, "country": c.country,
        "kind": TIER_TEXT[c.tier] + (", leisure destination" if c.leisure else ""),
        "airports": list(c.airports) or [c.code],
        "time_zone": c.tz, "utc_offset": utc,
        "local_time_now": local_now.strftime("%a %d %b %Y, %H:%M"),
        "nearby_cities": near,
        "worth_adding": recommendations(c, nights),
        "worth_adding_basis": ("Ranked by rough door-to-door time (road or rail at about "
                               f"{ROAD_KMH} km/h; flights plus {AIRPORT_HOURS:g} h for airports)"
                               + (f" and what fits a {nights}-night trip" if nights else "")
                               + ". Distances and places are real; times are estimates."),
        "direct_flights_to": len(direct),
        "direct_flight_examples": [d.name for d in direct[:8]],
        "stay_types": _stay_types(c),
        "things_to_do": _activities(c),
        "transfers": "airport shuttles and private cars: search_transfers",
        "local_cabs": "rides within the city and 4 h / 8 h rentals: search_cabs",
        "prices": "Indian rupees (INR), sample data",
        "source": "Places, airports and time zones: OurAirports reference data. "
                  "Flights, trains, buses, cabs, stays, tours and transfers: synthetic "
                  "sample data.",
    }
    if from_city:
        o = resolve_city(from_city, "origin city")
        if o.code != c.code:
            if routes.has_route(o.code, c.code):
                out["getting_there"] = f"Direct flights from {o.name}."
            else:
                ps = routes.paths(o.code, c.code, 1)
                out["getting_there"] = (
                    f"No direct flight from {o.name}; fly via "
                    + " and ".join(h.name for h in ps[0]) + "." if ps else
                    f"No route from {o.name} in the sample data.")
            out["distance_km_from"] = int(round(distance_km(o, c)))
            # D58: ground modes, with the same fares and times the searches return
            ways = ground.estimates(o, c)
            if ways:
                out["getting_there_by_ground"] = [
                    {k: v for k, v in w.items() if not k.startswith("_")} for w in ways]
                out["getting_there"] += " " + ground.estimates_text(o, c) + (
                    " Compare them on a date: compare_modes_route.")
    recs = out["worth_adding"]
    near_txt = ("; ".join(f"{r['city']} (~{r['about_hours']:g} h {r['how']}, {r['fits']})"
                          for r in recs[:4])
                or "nothing practical within reach" + (f" of a {nights}-night trip" if nights
                                                        else ""))
    acts = "; ".join(a["name"] for a in out["things_to_do"][:4])
    out["summary"] = "\n".join(x for x in (
        f"**{c.name}, {c.country}** ({c.code}) · {out['kind']}",
        f"- Local time {out['local_time_now']} ({utc}) · airports {', '.join(out['airports'])}",
        out.get("getting_there") and f"- {out['getting_there']}",
        f"- Stays: {', '.join(out['stay_types'])}",
        f"- Things to do: {acts}",
        f"- Worth adding: {near_txt}",
        "- Sample data: bookable flights, stays, tours and prices are simulated; places, "
        "landmarks and distances are real.",
    ) if x)
    return out
