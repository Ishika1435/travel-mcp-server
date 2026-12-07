"""D49: global places, the in-memory route network, and inventory generated on demand."""

from __future__ import annotations

from datetime import date, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select

from receipts.domain import generate, routes, search
from receipts.domain.cities import (
    BY_CODE, CITIES, COUNTRIES, LEGACY_CITIES, LEGACY_CODES, resolve_city,
)
from receipts.errors import DomainError
from receipts.models import Inventory, InventoryScope
from receipts.seed import checksum, db_checksum, generate as seed_generate
from twostep import confirm_and_book


# --- places -----------------------------------------------------------------------------


def test_at_least_500_cities_in_100_countries_with_valid_zones():
    assert len(CITIES) >= 500 and len(COUNTRIES) >= 100
    assert len({c.code for c in CITIES}) == len(CITIES)
    for c in CITIES:
        ZoneInfo(c.tz)
        assert len(c.code) == 3 and len(c.name) <= 60 and len(c.country_code) == 2
        assert c.tier in ("hub", "major", "regional")


def test_legacy_ten_keep_their_exact_records():
    for c in LEGACY_CITIES:
        g = BY_CODE[c.code]
        assert (g.name, g.state, g.lat, g.lon, g.metro, g.aliases) == (
            c.name, c.state, c.lat, c.lon, c.metro, c.aliases)
        assert g.tz == "Asia/Kolkata" and g.country_code == "IN"


@pytest.mark.parametrize("raw,code", [
    ("London", "LHR"), ("LGW", "LHR"), ("paris, france", "CDG"), ("Bombay", "BOM"),
    ("New York", "JFK"), ("Sao Paulo", None), ("Zürich", None), ("dubai", "DXB"),
])
def test_global_names_airports_and_accents_resolve(raw, code):
    c = resolve_city(raw)
    if code:
        assert c.code == code


def test_ambiguous_name_asks_which_one():
    with pytest.raises(DomainError) as e:
        resolve_city("Hamilton")
    assert "more than one" in e.value.message and "Bermuda" in e.value.message
    assert "Canada" in e.value.message
    assert resolve_city("Hamilton, Canada").country == "Canada"


def test_a_country_lists_its_cities():
    with pytest.raises(DomainError) as e:
        resolve_city("Japan")
    assert "is a country" in e.value.message and "Tokyo" in e.value.message


# --- routes -----------------------------------------------------------------------------


def test_legacy_routes_are_exactly_the_seed_among_the_ten():
    from receipts.domain.cities import routes as legacy_routes
    legacy = {(o.code, d.code) for o, d in legacy_routes()}
    among_ten = {(o, d) for o, d in routes.network() if o in LEGACY_CODES and d in LEGACY_CODES}
    assert among_ten == legacy and len(legacy) == 54
    assert not routes.has_route("GOI", "JAI")
    assert [c.code for c in routes.connections("GOI", "JAI")] == ["BOM", "DEL"]


def test_network_is_symmetric_and_every_city_is_connected():
    net = routes.network()
    assert all((d, o) in net for o, d in net)
    assert all(routes.destinations_from(c.code) for c in CITIES)
    assert routes.has_route("BOM", "LHR") and routes.has_route("LHR", "BOM")


def test_far_pairs_get_a_one_or_two_stop_path():
    for o, d in (("COK", "LIS"), ("VNS", "CDG"), ("GOI", "JFK")):
        if not routes.has_route(o, d):
            p = routes.paths(o, d)
            assert p and all(1 <= len(x) <= 2 for x in p)


# --- generation -------------------------------------------------------------------------


def test_generation_is_deterministic_and_ids_fit():
    day = date(2027, 5, 14)
    a = generate.flight_rows("BOM", "LHR", day) + generate.stay_rows("CDG", day) \
        + generate.activity_rows("JFK", day)
    b = generate.flight_rows("BOM", "LHR", day) + generate.stay_rows("CDG", day) \
        + generate.activity_rows("JFK", day)
    assert checksum(a) == checksum(b) and len(a) > 20
    for r in a:
        assert len(r["id"]) <= 40 and len(r["product_code"]) <= 20 and len(r["title"]) <= 120
        assert r["price_paise"] > 0 and r["price_paise"] % 100 == 0
        assert r["ends_at"] > r["starts_at"] and r["provider"] == "synthetic-g"


def test_flight_departs_in_origin_time_and_lands_in_real_time():
    day = date(2027, 5, 14)
    for r in generate.flight_rows("LHR", "JFK", day):
        local = r["starts_at"].astimezone(ZoneInfo("Europe/London"))
        assert local.date() == day  # the departure slot is London wall-clock time
        mins = (r["ends_at"] - r["starts_at"]).total_seconds() / 60
        assert mins == r["attrs"]["duration_min"]


def test_legacy_routes_continue_after_march_with_the_same_flight_numbers():
    seeded = {r["product_code"] for r in seed_generate()
              if r["kind"] == "flight" and r["origin_code"] == "DEL" and r["city_code"] == "BOM"}
    later = {r["product_code"] for r in generate.flight_rows("DEL", "BOM", date(2027, 5, 1))}
    assert later == seeded


def test_villas_sleep_six_and_hostels_one():
    types = {p["type"]: p["max_guests"] for p in generate.property_defs("GOI")}
    assert types.get("villa") == 6
    hostel = [p for c in ("LHR", "CDG", "BKK", "SIN") for p in generate.property_defs(c)
              if p["type"] == "hostel"]
    assert hostel and all(p["max_guests"] == 1 for p in hostel)
    assert generate.units_needed(5, 6) == 1 and generate.units_needed(5, 2) == 3


# --- against Postgres -------------------------------------------------------------------


def test_ensure_is_idempotent_and_never_touches_the_seed_checksum(db, now):
    before = db_checksum(db)
    days = [date(2027, 6, 1), date(2027, 6, 2)]
    added = generate.ensure_flights(db, "BOM", "LHR", days)
    assert added > 0
    assert generate.ensure_flights(db, "BOM", "LHR", days) == 0
    scopes = db.scalar(select(func.count()).select_from(InventoryScope)
                       .where(InventoryScope.scope.like("F:BOM:LHR:2027-06-0%")))
    assert scopes == 2
    assert db_checksum(db) == before
    # Legacy pairs inside the seed window generate nothing: the seed has them.
    assert generate.ensure_flights(db, "DEL", "BOM", [date(2027, 2, 10)]) == 0
    db.rollback()


def test_search_and_book_an_international_flight(db, now):
    from receipts.domain import trips
    from receipts.models import Receipt
    out = search.search_flights(db, origin="Mumbai", destination="London", date="2027-05-20",
                                passengers=1, max_price_rupees=None, sort_by="price",
                                limit=3, now=now)
    assert out["count"] >= 1
    r = out["results"][0]
    assert r["departs"].endswith("IST") and r["arrives"].endswith("BST")
    rid = trips.create(db, budget_rupees=200000, travellers=1, home_city="Mumbai",
                       label="global", preferences=None, now=now)
    trip_id = db.get(Receipt, rid).trip_id
    booked, dup = confirm_and_book(db, trip_id=trip_id, quote_id=r["quote_id"], now=now)
    assert dup is False
    from receipts.domain import receipts as rc
    assert rc.verify(db, booked)["valid"]
    db.rollback()


def test_stay_filters_and_units(db, now):
    out = search.search_stays(db, city="Goa", check_in="2027-02-10", check_out="2027-02-12",
                              guests=5, max_price_per_night_rupees=None, min_rating=None,
                              sort_by="price", limit=10, now=now, property_type="villa")
    assert out["count"] >= 1
    assert all(r["property_type"] == "villa" and r["rooms"] == 1 for r in out["results"])
    out = search.search_stays(db, city="Paris", check_in="2027-05-10", check_out="2027-05-12",
                              guests=2, max_price_per_night_rupees=None, min_rating=None,
                              sort_by="price", limit=10, now=now, amenities=["kitchen"])
    assert out["count"] >= 1
    assert all("kitchen" in r["amenities"] for r in out["results"])
    assert out["results"][0]["check_in"].endswith("CEST")
    with pytest.raises(DomainError):
        search.search_stays(db, city="Paris", check_in="2027-05-10", check_out="2027-05-12",
                            guests=2, max_price_per_night_rupees=None, min_rating=None,
                            sort_by="price", limit=10, now=now, property_type="castle")
    db.rollback()


def test_transfers_only_when_asked(db, now):
    plain = search.search_activities(db, city="Goa", date="2027-02-10", participants=2,
                                     category=None, max_price_rupees=None, sort_by="time",
                                     limit=20, now=now)
    assert all(r["category"] != "transfer" for r in plain["results"])
    t = search.search_activities(db, city="Goa", date="2027-02-10", participants=2,
                                 category="transfer", max_price_rupees=None, sort_by="time",
                                 limit=20, now=now)
    assert t["count"] >= 1 and all(r["category"] == "transfer" for r in t["results"])
    db.rollback()


def test_no_direct_flight_suggests_a_path_without_queries(db, now):
    out = search.search_flights(db, origin="Kochi", destination="Lisbon", date="2027-05-20",
                                passengers=1, max_price_rupees=None, sort_by="price",
                                limit=3, now=now)
    assert out["count"] == 0 and "no direct flights" in out["message"]
    assert any("then" in a for a in out["alternatives"])
    db.rollback()


def test_generated_rows_never_change(db, now):
    generate.ensure_stays(db, "CDG", [date(2027, 7, 1)])
    first = {r.id: (r.price_paise, r.capacity_total) for r in db.scalars(
        select(Inventory).where(Inventory.id.like("GH-CDG-%-20270701")))}
    assert first  # D54: v2 stays use GH- product codes
    db.commit()
    assert generate.ensure_stays(db, "CDG", [date(2027, 7, 1)]) == 0
    again = {r["id"]: (r["price_paise"], r["capacity_total"])
             for r in generate.stay_rows("CDG", date(2027, 7, 1))}
    assert {k: v for k, v in again.items() if k in first} == first


# --- D54: inventory v2 -------------------------------------------------------------------


def test_curated_cities_use_real_places_and_neighbourhoods():
    from receipts.domain import attractions
    rows = generate.activity_rows("CDG", date(2027, 5, 11))
    titles = {r["title"] for r in rows}
    assert "Louvre Museum highlights visit" in titles
    real = [r for r in rows if r["attrs"]["category"] != "transfer"]
    assert all("sample data" in r["attrs"]["source"] for r in real)
    areas = {p["area"] for p in generate.property_defs("CDG")}
    assert areas <= set(attractions.neighbourhoods("CDG"))
    # No invented place names anywhere else.
    generic = {p["area"] for p in generate.property_defs("BHX")} if "BHX" in BY_CODE else set()
    assert not ({"Old Town", "Airport District"} & generic)


def test_hubs_have_more_accommodation_variety():
    defs = generate.property_defs("LHR")
    assert len(defs) >= 10
    assert {"hotel", "apartment", "hostel", "homestay"} <= {d["type"] for d in defs}
    assert {"budget", "luxury", "boutique"} <= {d["tier"] for d in defs}


def test_transfers_both_ways_shared_and_private():
    rows = [r for r in generate.activity_rows("LHR", date(2027, 5, 11))
            if r["attrs"]["category"] == "transfer"]
    kinds = {(r["attrs"]["direction"], r["attrs"]["vehicle"]) for r in rows}
    assert kinds == {("to_city", "shared shuttle"), ("to_airport", "shared shuttle"),
                     ("to_city", "private car"), ("to_airport", "private car")}


def test_private_car_is_priced_per_car_and_filters_by_direction_and_time(db, now):
    out = search.search_activities(db, city="London", date="2027-05-11", participants=4,
                                   category="transfer", max_price_rupees=None,
                                   sort_by="time", limit=20, now=now, direction="to_city",
                                   after="14:30")
    assert out["count"] >= 1
    for r in out["results"]:
        assert "airport to central London" in r["activity"]
        assert r["starts"] >= "11 May 2027, 14:30"
    cars = [r for r in out["results"] if "per car" in r["activity"]]
    assert cars and all("2 car(s)" in r["price_basis"] for r in cars)
    db.rollback()


def test_old_generated_rows_are_kept_but_not_offered(db, now):
    from receipts.models import Inventory as Inv
    old = dict(id="GS-CDG-P1-20270801", kind="stay", provider="synthetic-g",
               product_code="GS-CDG-P1", title="Old v1 stay", city_code="CDG",
               starts_at=generate._at(date(2027, 8, 1), generate.time(14, 0), BY_CODE["CDG"]),
               ends_at=generate._at(date(2027, 8, 2), generate.time(11, 0), BY_CODE["CDG"]),
               price_paise=100000, capacity_total=5, capacity_left=5, attrs={})
    db.add(Inv(**old))
    db.flush()
    out = search.search_stays(db, city="Paris", check_in="2027-08-01", check_out="2027-08-02",
                              guests=1, max_price_per_night_rupees=None, min_rating=None,
                              sort_by="price", limit=20, now=now)
    assert "Old v1 stay" not in {r["hotel"] for r in out["results"]}
    assert db.get(Inv, "GS-CDG-P1-20270801") is not None
    db.rollback()
