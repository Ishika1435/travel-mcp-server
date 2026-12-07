"""Search filters, results, quotes and plain-words errors against seeded Postgres."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import func, select, update

from receipts.domain import search
from receipts.errors import DomainError
from receipts.models import Inventory, Quote, QuoteLine


def flights(db, now, **kw):
    args = dict(origin="Delhi", destination="Mumbai", date="2026-12-18", passengers=1,
                max_price_rupees=None, sort_by="price", limit=8, now=now)
    args.update(kw)
    return search.search_flights(db, **args)


def stays(db, now, **kw):
    args = dict(city="Goa", check_in="2026-12-18", check_out="2026-12-21", guests=2,
                max_price_per_night_rupees=None, min_rating=None, sort_by="price", limit=8,
                now=now)
    args.update(kw)
    return search.search_stays(db, **args)


def activities(db, now, **kw):
    args = dict(city="Jaipur", date="2026-12-18", participants=2, category=None,
                max_price_rupees=None, sort_by="time", limit=8, now=now)
    args.update(kw)
    return search.search_activities(db, **args)


# --- flights ---------------------------------------------------------------


def test_flights_basic_shape(db, now):
    out = flights(db, now)
    assert out["ok"] and out["source"] == "sample data" and out["count"] == 4
    first = out["results"][0]
    for key in ("quote_id", "quoted_price_inr", "quoted_price", "quote_expires_at",
                "departs", "arrives", "flight", "seats"):
        assert key in first
    assert first["quote_id"].startswith("q_")
    assert first["departs"].endswith("IST") and first["quoted_price"].startswith("₹")


def test_flights_sorted_by_price_then_departure(db, now):
    prices = [r["quoted_price_inr"] for r in flights(db, now)["results"]]
    assert prices == sorted(prices)
    times = [r["departs"] for r in flights(db, now, sort_by="departure")["results"]]
    assert times == sorted(times)


def test_passengers_multiply_price(db, now):
    one = {r["flight"]: r["quoted_price_inr"] for r in flights(db, now)["results"]}
    three = {r["flight"]: r["quoted_price_inr"] for r in flights(db, now, passengers=3)["results"]}
    for f, p in three.items():
        assert p == one[f] * 3


def test_max_price_filter(db, now):
    all_ = flights(db, now)["results"]
    cap = sorted(r["quoted_price_inr"] for r in all_)[1]
    out = flights(db, now, max_price_rupees=cap)
    assert 1 <= out["count"] < len(all_)
    assert all(r["quoted_price_inr"] <= cap for r in out["results"])


def test_max_price_too_low_explains_cheapest(db, now):
    out = flights(db, now, max_price_rupees=100)
    assert out["ok"] and out["count"] == 0
    assert "cheapest" in out["alternatives"][0]


def test_limit(db, now):
    assert flights(db, now, limit=2)["count"] == 2


def test_quotes_written_with_lines_and_15_minute_expiry(db, now):
    out = flights(db, now, passengers=2)
    qid = out["results"][0]["quote_id"]
    q = db.get(Quote, qid)
    assert q.units == 2 and q.kind == "flight"
    assert q.expires_at == now + timedelta(minutes=15)
    assert q.price_paise == out["results"][0]["quoted_price_inr"] * 100
    lines = db.scalars(select(QuoteLine).where(QuoteLine.quote_id == qid)).all()
    assert len(lines) == 1 and lines[0].units == 2


def test_no_direct_route_suggests_hub(db, now):
    out = flights(db, now, origin="Goa", destination="Jaipur")
    assert out["ok"] and out["count"] == 0
    assert "no direct flights" in out["message"]
    assert any("then" in a for a in out["alternatives"])


def test_sold_out_day_suggests_nearby_dates(db, now):
    db.execute(update(Inventory).where(
        Inventory.kind == "flight", Inventory.origin_code == "DEL", Inventory.city_code == "BOM",
        Inventory.id.like("%-20261218"),
    ).values(capacity_left=0))
    out = flights(db, now)
    assert out["count"] == 0
    assert out["alternatives"][0].startswith("Try ") and "Dec 2026" in out["alternatives"][0]


def test_scarce_flight_hidden_for_big_group(db, now):
    scarce = db.scalar(select(Inventory).where(
        Inventory.kind == "flight", Inventory.capacity_total == 1,
        Inventory.starts_at > now + timedelta(days=1)).limit(1))
    day = scarce.starts_at.date().isoformat()
    kw = dict(origin=scarce.origin_code, destination=scarce.city_code, date=day, limit=20)
    one = {r["flight"] for r in flights(db, now, **kw)["results"]}
    two = {r["flight"] for r in flights(db, now, passengers=2, **kw)["results"]}
    assert scarce.title in one and scarce.title not in two


@pytest.mark.parametrize("kw,needle", [
    (dict(origin="Atlantis"), "don't have origin city 'Atlantis'"),
    (dict(destination="Delhi"), "both Delhi"),
    (dict(date="2026-11-01"), "in the past"),
    (dict(date="18-12-2026"), "YYYY-MM-DD"),
    (dict(date="2028-05-01"), "outside the sample data"),
    (dict(passengers=0), "passengers"),
    (dict(passengers=12), "passengers"),
    (dict(sort_by="cheapest"), "sort_by"),
    (dict(max_price_rupees=-5), "positive amount"),
    (dict(limit=50), "results"),
])
def test_flight_input_errors(db, now, kw, needle):
    before = db.scalar(select(func.count()).select_from(Quote))
    with pytest.raises(DomainError) as e:
        flights(db, now, **kw)
    assert needle in e.value.message
    assert len(e.value.alternatives) == 2
    assert db.scalar(select(func.count()).select_from(Quote)) == before


def test_departures_earlier_today_are_hidden(db, now):
    late = now.replace(day=18, month=12, hour=15)
    out = flights(db, late)
    assert all(int(r["departs"].split(", ")[1][:2]) >= 15 for r in out["results"])


# --- stays -----------------------------------------------------------------


def test_stays_total_is_sum_of_nights_times_rooms(db, now):
    out = stays(db, now, guests=3)  # 2 rooms
    assert out["ok"] and out["count"] >= 1
    r = out["results"][0]
    assert r["nights"] == 3 and r["rooms"] == 2
    lines = db.execute(select(QuoteLine.unit_price_paise, QuoteLine.units)
                       .where(QuoteLine.quote_id == r["quote_id"])).all()
    assert len(lines) == 3
    assert sum(p * u for p, u in lines) == r["quoted_price_inr"] * 100


def test_stays_need_every_night_free(db, now):
    target = stays(db, now)["results"][0]["hotel"]
    db.execute(update(Inventory).where(
        Inventory.kind == "stay", Inventory.title == target,
        Inventory.id.like("%-20261219")).values(capacity_left=0))
    hotels = [r["hotel"] for r in stays(db, now)["results"]]
    assert target not in hotels
    assert target in [r["hotel"] for r in stays(db, now, check_in="2026-12-20")["results"]]


def test_stays_rating_filter_and_sort(db, now):
    out = stays(db, now, min_rating=4.4, sort_by="rating")
    ratings = [r["rating"] for r in out["results"]]
    assert ratings and all(x >= 4.4 for x in ratings) and ratings == sorted(ratings, reverse=True)


def test_stays_price_filter_explains(db, now):
    out = stays(db, now, max_price_per_night_rupees=200)
    assert out["count"] == 0 and "cheapest" in out["alternatives"][0]


@pytest.mark.parametrize("kw,needle", [
    (dict(check_out="2026-12-18"), "must be after"),
    (dict(check_out="2026-12-10"), "must be after"),
    (dict(check_in="2027-01-01", check_out="2027-02-15"), "at most 30 nights"),
    (dict(guests=9), "guests"),
    (dict(min_rating=7), "min_rating"),
    (dict(city="Ooty"), "Ooty"),
])
def test_stay_input_errors(db, now, kw, needle):
    with pytest.raises(DomainError) as e:
        stays(db, now, **kw)
    assert needle in e.value.message


def test_last_checkout_is_window_end(db, now):
    assert stays(db, now, check_in="2027-03-29", check_out="2027-03-31")["count"] >= 1


# --- activities -------------------------------------------------------------


def test_activities_sorted_by_time_with_quotes(db, now):
    out = activities(db, now)
    starts = [r["starts"] for r in out["results"]]
    assert out["count"] >= 3 and starts == sorted(starts)
    assert all(r["quote_id"].startswith("q_") for r in out["results"])


def test_activity_category_filter(db, now):
    out = activities(db, now, category="adventure")
    assert out["count"] >= 1 and all(r["category"] == "adventure" for r in out["results"])


def test_activity_closed_day(db, now):
    # Block-printing workshop in Sanganer is closed on Sundays (weekday 6); 20 Dec 2026 is a Sunday.
    names = [r["activity"] for r in activities(db, now, date="2026-12-20")["results"]]
    assert "Block-printing workshop in Sanganer" not in names


def test_activity_bad_category(db, now):
    with pytest.raises(DomainError, match="category"):
        activities(db, now, category="nightlife")  # D54: shopping is a real category now
