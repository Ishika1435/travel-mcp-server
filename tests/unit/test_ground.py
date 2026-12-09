"""D58: ground transport (trains, buses, cabs) as sample inventory, searched, compared with
flights, and booked like flights."""

from __future__ import annotations

from datetime import date

import pytest

from receipts.domain import destination, ground, modes, search
from receipts.domain.cities import BY_CODE
from receipts.errors import DomainError

PNQ, AGR = BY_CODE["PNQ"], BY_CODE["AGR"]
DAY = date(2026, 12, 29)


# --- generation: pure, no database ----------------------------------------------------


def test_same_query_gives_the_same_options():
    for make in (ground.train_rows, ground.bus_rows, ground.cab_rows):
        ground.train_defs.cache_clear(), ground.bus_defs.cache_clear(), ground.cab_defs.cache_clear()
        first = make("PNQ", "AGR", DAY)
        ground.train_defs.cache_clear(), ground.bus_defs.cache_clear(), ground.cab_defs.cache_clear()
        assert make("PNQ", "AGR", DAY) == first and first
    assert ground.local_rows("AGR", DAY) == ground.local_rows("AGR", DAY)
    ids = [r["id"] for r in ground.train_rows("PNQ", "AGR", DAY)
           + ground.bus_rows("PNQ", "AGR", DAY) + ground.cab_rows("PNQ", "AGR", DAY)
           + ground.local_rows("AGR", DAY)]
    assert len(ids) == len(set(ids)) and max(map(len, ids)) <= 40


def test_pune_agra_train_fares_and_time_match_the_calibration():
    trains = ground.train_defs("PNQ", "AGR")
    assert 2 <= len(trains) <= 4
    assert 1300 <= ground.road_km(PNQ, AGR) <= 1500
    for t in trains:
        assert len(t["no"]) == 5 and t["no"].isdigit()
        assert 19 * 60 <= t["minutes"] <= 27 * 60, t["minutes"]
        fares = {c["code"]: c["rupees"] for c in t["classes"]}
        km = t["km"]
        for code, (lo, hi) in {"SL": (0.45, 0.55), "3AC": (1.10, 1.45), "2AC": (1.60, 2.00),
                               "1AC": (2.70, 3.40)}.items():
            if code in fares:
                assert lo * km - 5 <= fares[code] <= hi * km + 5, (code, fares[code])
    sl = [c["rupees"] for t in trains for c in t["classes"] if c["code"] == "SL"]
    assert sl and 550 <= min(sl) <= 800
    assert any(19 * 60 <= t["minutes"] <= 25 * 60 for t in trains)  # about 23 hours


def test_rows_show_seats_per_class_and_say_sample_data():
    rows = ground.train_rows("PNQ", "AGR", DAY)
    assert {r["attrs"]["class"] for r in rows} >= {"SL", "3AC", "2AC"}
    for r in rows:
        assert r["kind"] == "train" and r["origin_code"] == "PNQ" and r["city_code"] == "AGR"
        assert r["capacity_left"] == r["capacity_total"] >= 1
        assert "sample data" in r["attrs"]["source"]
        assert r["attrs"]["train_no"] in r["title"] and r["attrs"]["class"] in r["title"]


def test_bus_and_cab_price_and_speed_ranges():
    km = ground.road_km(PNQ, AGR)
    for b in ground.bus_defs("PNQ", "AGR"):
        assert 0.9 * km - 5 <= b["rupees"] <= 2.7 * km + 5
        assert abs(b["minutes"] - km / 40 * 60) <= 5
    for c in ground.cab_defs("PNQ", "AGR"):
        assert 11 * km <= c["rupees"] <= 16 * km + ground.TWO_DRIVER_ALLOWANCE + 5
        assert c["minutes"] >= km / 50 * 60
    nearby = ground.cab_defs("BOM", "PNQ")  # a short drive: one driver, no allowance
    assert nearby and not nearby[0]["long_drive"]
    hours = {x["hours"] for x in ground.local_defs("AGR") if x["service"] == "local_rental"}
    assert hours == {4, 8}


def test_buses_run_mostly_in_the_evening():
    deps = [b["dep"].hour for o, d in (("PNQ", "AGR"), ("DEL", "JAI"), ("BOM", "GOI"),
                                       ("BLR", "MAA"), ("HYD", "BLR"), ("DEL", "AGR"))
            for b in ground.bus_defs(o, d)]
    assert sum(h >= 17 for h in deps) > len(deps) / 2


@pytest.mark.parametrize("kind", ["train", "bus", "cab"])
def test_no_ground_between_countries_or_continents(kind):
    for o, d in (("DEL", "LHR"), ("BOM", "DXB"), ("CDG", "JFK")):
        reason = ground.why_not(kind, BY_CODE[o], BY_CODE[d])
        assert reason and "within one country" in reason
    assert not ground.train_defs("DEL", "LHR") and not ground.bus_defs("DEL", "LHR")
    assert not ground.cab_defs("DEL", "LHR")


def test_distance_limits():
    tvm, del_ = BY_CODE["TRV"], BY_CODE["DEL"]  # ~2,800 km by rail
    assert ground.road_km(tvm, del_) > ground.TRAIN_MAX_KM
    assert "up to 2,500 km" in ground.why_not("train", tvm, del_)
    assert ground.why_not("bus", tvm, del_) and ground.why_not("cab", tvm, del_)
    assert ground.why_not("train", PNQ, AGR) is None and ground.why_not("bus", PNQ, AGR) is None


def test_estimates_are_the_search_fares():
    est = {e["mode"]: e for e in ground.estimates(PNQ, AGR)}
    assert set(est) == {"train", "bus", "cab"}
    cheapest_sl = min(c["rupees"] for t in ground.train_defs("PNQ", "AGR") for c in t["classes"])
    assert est["train"]["_paise"] == cheapest_sl * 100
    assert ground.estimates(BY_CODE["DEL"], BY_CODE["LHR"]) == []


def test_destination_info_lists_ground_modes(now):
    out = destination.info("Agra", now, "Pune")
    modes_listed = [w["mode"] for w in out["getting_there_by_ground"]]
    assert modes_listed == ["train", "bus", "cab"]
    assert "By ground: train" in out["getting_there"] and "compare_modes_route" in out["summary"]
    assert "getting_there_by_ground" not in destination.info("London", now, "Delhi")


def test_duration_text_round_trips():
    assert modes._minutes(search._duration(23 * 60 + 5)) == 23 * 60 + 5
    assert modes._minutes(search._duration(45)) == 45


# --- searches and the comparison (Postgres, CI) ----------------------------------------


def _common(now):
    return dict(date=DAY.isoformat(), passengers=2, sort_by="price", limit=5, now=now)


def test_search_trains_pune_agra(db, now):
    out = search.search_trains(db, origin="Pune", destination="Agra", travel_class=None,
                               max_price_rupees=None, **_common(now))
    assert out["ok"] and out["count"] >= 1 and out["kind"] == "trains", out
    assert out["source"] == "sample data"
    r = out["results"][0]
    assert r["quote_id"].startswith("q_") and r["quote_expires_at"]
    assert "free_cancellation_until" in r and r["refund_if_cancelled_now"].endswith("(100%)")
    assert r["class"] in ("SL", "3AC", "2AC", "1AC") and "for 2 passengers" in r["price_basis"]
    prices = [x["quoted_price_inr"] for x in out["results"]]
    assert prices == sorted(prices)
    only = search.search_trains(db, origin="Pune", destination="Agra", travel_class="3a",
                                max_price_rupees=None, **_common(now))
    assert only["count"] >= 1 and {x["class"] for x in only["results"]} == {"3AC"}


def test_search_trains_between_continents_finds_nothing_and_says_why(db, now):
    out = search.search_trains(db, origin="Delhi", destination="London", travel_class=None,
                               max_price_rupees=None, **_common(now))
    assert out["ok"] and out["count"] == 0 and "within one country" in out["message"]
    assert any("search_flights" in a for a in out["alternatives"])
    with pytest.raises(DomainError):
        search.search_trains(db, origin="Pune", destination="Agra", travel_class="business",
                             max_price_rupees=None, **_common(now))


def test_search_buses_and_cabs(db, now):
    bus = search.search_buses(db, origin="Pune", destination="Agra", max_price_rupees=None,
                              **_common(now))
    assert bus["ok"] and bus["count"] >= 1 and bus["results"][0]["bus_type"]
    cab = search.search_cabs(db, city=None, origin="Pune", destination="Agra", kind="intercity",
                             hours=None, **_common(now))
    assert cab["ok"] and cab["count"] >= 1
    r = cab["results"][0]
    assert r["cars"] == 1 and r["price_per_car"] == r["quoted_price"] and r["vehicle"] == "Sedan"
    six = search.search_cabs(db, city=None, origin="Pune", destination="Agra", kind="intercity",
                             hours=None, **{**_common(now), "passengers": 6})
    assert all(x["cars"] == 1 if x["vehicle"] == "SUV" else x["cars"] == 2
               for x in six["results"])
    rent = search.search_cabs(db, city="Agra", origin=None, destination=None,
                              kind="local_rental", hours=8, **_common(now))
    assert rent["count"] >= 1 and all("8 hours" in x["cab"] for x in rent["results"])
    with pytest.raises(DomainError):
        search.search_cabs(db, city="Agra", origin=None, destination=None, kind="local_ride",
                           hours=4, **_common(now))


def test_compare_modes_pune_agra_two_passengers(db, now):
    out = modes.compare_route(db, origin="Pune", destination="Agra", date=DAY.isoformat(),
                              passengers=2, now=now)
    assert out["ok"] and out["count"] >= 4, out
    kinds = {o["kind"] for o in out["options"]}
    assert kinds == {"flight", "train", "bus", "cab"}
    for line in ("Cheapest = ", "Fastest door-to-door = ", "Best balance = "):
        assert line in out["summary"]
    ids = {o["quote_id"] for o in out["options"]}
    for k in ("cheapest", "fastest_door_to_door", "best_balance"):
        assert out[k]["quote_id"] in ids and out[k]["why"]
    assert out["fastest_door_to_door"]["option"].startswith("Flight")
    cheapest = min(out["options"], key=lambda o: int(o["total"][1:].replace(",", "")))
    assert out["cheapest"]["quote_id"] == cheapest["quote_id"]
    flight = next(o for o in out["options"] if o["kind"] == "flight")
    assert flight["door_to_door"] != flight["travel_time"]  # airports added


def test_compare_modes_without_ground_still_lists_flights(db, now):
    out = modes.compare_route(db, origin="Mumbai", destination="London", date=DAY.isoformat(),
                              passengers=1, now=now)
    assert out["ok"] and {o["kind"] for o in out["options"]} == {"flight"}
    assert any(m.startswith("Train:") for m in out["not_available"])


def test_plan_trip_adds_getting_there_only_when_asked(db, now):
    from receipts.domain import plan

    args = dict(origin="Pune", destination="Agra", depart=DAY.isoformat(), return_date=None,
                travellers=2, nights=2, budget_rupees=None, style="balanced", now=now)
    plain = plan.plan(db, **args)
    assert "getting_there" not in plain
    with_ground = plan.plan(db, **args, include_ground=True)
    assert {o["kind"] for o in with_ground["getting_there"]["options"]} >= {"train", "bus"}
