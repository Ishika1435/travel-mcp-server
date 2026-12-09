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


# --- booking (Phase 2): trains and cabs book, change, cancel and refund like flights ----


def _trip(db, now, budget=200000):
    from receipts.domain import trips
    from receipts.models import Receipt

    rid = trips.create(db, budget_rupees=budget, travellers=2, home_city="Pune", label=None,
                       preferences=None, now=now)
    return db.get(Receipt, rid).trip_id


def _book(db, now, trip_id, quote_id):
    from twostep import confirm_and_book

    from receipts.models import Receipt

    rid, _ = confirm_and_book(db, trip_id=trip_id, quote_id=quote_id, now=now)
    return db.get(Receipt, rid)


def _trains(db, now, **kw):
    return search.search_trains(db, origin="Pune", destination="Agra", travel_class=kw.pop(
        "travel_class", "3AC"), max_price_rupees=None, **{**_common(now), **kw})["results"]


def test_book_a_train_shows_number_and_class_everywhere(db, now):
    from receipts.domain import booking, itinerary_view, receipt_text, trips

    trip_id = _trip(db, now)
    opt = _trains(db, now)[0]
    step1 = booking.request_confirmation(db, trip_id=trip_id, quote_id=opt["quote_id"], now=now)
    assert step1["details"]["kind"] == "train" and step1["details"]["from_to"] == "Pune to Agra"
    assert opt["train_no"] in step1["details"]["what"] and "3AC" in step1["details"]["what"]
    r = _book(db, now, trip_id, opt["quote_id"])
    out = booking.reply(db, r.id, False)
    assert out["ok"] and out["booking"]["kind"] == "train"
    assert opt["train_no"] in out["booking"]["what"] and "Pune to Agra" in out["booking"]["what"]
    assert "IST" in out["booking"]["starts"]
    text = receipt_text.receipt_text(db, r.id)
    assert opt["train_no"] in text and "3AC (AC 3-tier)" in text and "2 passenger(s)" in text
    it = itinerary_view.itinerary(db, trip_id)
    assert "🚆" in it["summary"] and "arrives" in it["summary"] and opt["train_no"] in it["summary"]
    summ = trips.summary(db, trip_id, now)
    assert summ["items"][0]["kind"] == "train" and summ["items"][0]["cancellation"]


def test_cancel_a_train_refunds_in_full_and_the_chain_holds(db, now):
    from receipts.domain import changes, trips
    from receipts.domain import receipts as rc

    trip_id = _trip(db, now)
    opt = _trains(db, now)[0]
    r = _book(db, now, trip_id, opt["quote_id"])
    pv = changes.preview(db, trip_id=trip_id, booking_id=r.booking_id, action="cancel",
                         new_quote_id=None, now=now)
    assert pv["refund"] == opt["quoted_price"]  # 48+ hours ahead (and in the regret window)
    rid, dup = changes.approve(db, trip_id=trip_id, preview_id=pv["preview_id"],
                               action="cancel", now=now)
    assert not dup
    out = changes.reply(db, rid, False)
    assert out["ok"] and out["refund"] == opt["quoted_price"] and opt["train_no"] in out["message"]
    led = trips.ledger(db, trip_id)
    assert [e["type"] for e in led["entries"]] == ["charge", "refund"]
    assert led["receipt_chain"] == "intact" and led["trip_total"] == "₹0"
    for x in led["receipts"]:
        assert rc.verify(db, x["receipt_id"])["valid"]


def test_change_a_train_to_another_class(db, now):
    from receipts.domain import changes

    trip_id = _trip(db, now)
    first = _trains(db, now)[0]
    r = _book(db, now, trip_id, first["quote_id"])
    other = _trains(db, now, travel_class="2AC")[0]
    pv = changes.preview(db, trip_id=trip_id, booking_id=r.booking_id, action="change",
                         new_quote_id=other["quote_id"], now=now)
    rid, _ = changes.approve(db, trip_id=trip_id, preview_id=pv["preview_id"], action="change",
                             now=now)
    assert "2AC" in changes.reply(db, rid, False)["booking"]["what"]
    with pytest.raises(DomainError) as e:
        changes.preview(db, trip_id=trip_id, booking_id=r.booking_id, action="change",
                        new_quote_id=None, now=now)
    assert "already replaced" in e.value.message


def test_book_a_local_cab_and_a_bus(db, now):
    from receipts.domain import booking, itinerary_view

    trip_id = _trip(db, now)
    cab = search.search_cabs(db, city="Agra", origin=None, destination=None, kind="local_rental",
                             hours=4, **_common(now))["results"][0]
    r = _book(db, now, trip_id, cab["quote_id"])
    out = booking.reply(db, r.id, False)
    assert out["booking"]["kind"] == "cab" and "for 1 car(s)" in out["booking"]["what"]
    assert "4 hours" in out["booking"]["what"]
    bus = search.search_buses(db, origin="Pune", destination="Agra", max_price_rupees=None,
                              **_common(now))["results"][0]
    rb = _book(db, now, trip_id, bus["quote_id"])
    assert "bus" in booking.reply(db, rb.id, False)["booking"]["what"]
    s = itinerary_view.itinerary(db, trip_id)["summary"]
    assert "🚕" in s and "🚌" in s


def test_a_stay_depends_on_the_train_that_gets_there(db, now):
    from receipts.models import TripItem

    trip_id = _trip(db, now)
    train = _trains(db, now)[0]
    rt = _book(db, now, trip_id, train["quote_id"])
    stay = search.search_stays(db, city="Agra", check_in="2026-12-30", check_out="2027-01-01",
                               guests=2, max_price_per_night_rupees=None, min_rating=None,
                               sort_by="price", limit=1, now=now)["results"][0]
    rs = _book(db, now, trip_id, stay["quote_id"])
    t_item = db.query(TripItem).filter_by(booking_id=rt.booking_id).one()
    s_item = db.query(TripItem).filter_by(booking_id=rs.booking_id).one()
    assert t_item.depends_on is None and s_item.depends_on == t_item.id


def test_compare_options_ranks_trains_and_break_my_trip_refuses_them(db, now):
    from receipts.domain import compare, disruptions

    trip_id = _trip(db, now)
    opts = _trains(db, now, travel_class=None)
    out = compare.compare(db, trip_id=trip_id, quote_ids=[o["quote_id"] for o in opts[:3]],
                          priority="cheapest", now=now)
    assert out["ok"] and out["best"]["quote_id"] == opts[0]["quote_id"]
    r = _book(db, now, trip_id, opts[0]["quote_id"])
    with pytest.raises(DomainError) as e:
        disruptions.break_trip(db, trip_id=trip_id, booking_id=r.booking_id,
                               kind="flight_cancelled", delay_hours=None, now=now)
    assert "flight, stay and activity disruptions only" in e.value.message
