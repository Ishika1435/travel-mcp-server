"""Regression found live on 0.6.5: a broken stay must flag the activity during it, whatever
else has happened on the trip (a closed flight disruption, an open delay, or both).

The trip: BOM->HYD flight DS212 landing 08:40 on 15 Jan, a stay from 15 Jan, and the 18:30
Golconda show on 15 Jan, during the stay and on the flight's arrival day. MW213 (lands 10:05)
is the same-day replacement, still early enough with a 4-hour delay.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import select

from receipts.config import IST
from receipts.domain import disruptions, search
from receipts.models import Disruption, Receipt
from test_disruptions import DAY, approve, arrives, book, brk, item_of, new_trip, preview

CITY = "HYD"


def _end(when: str) -> datetime:
    return datetime.strptime(when.split(" to ")[1], "%d %b %Y, %H:%M IST").replace(tzinfo=IST)


def _start(act: dict) -> datetime:
    return datetime.strptime(act["starts"], "%d %b %Y, %H:%M IST").replace(tzinfo=IST)


def _trip(db, now, with_flight=True):
    trip_id = new_trip(db, now)
    f = None
    if with_flight:
        res = search.search_flights(db, origin="BOM", destination=CITY, date=DAY, passengers=2,
                                    max_price_rupees=None, sort_by="departure", limit=20,
                                    now=now)["results"]
        early = next(r for r in res if r["flight"].endswith("DS212"))
        assert arrives(early).hour == 8
        f = book(db, now, trip_id, early["quote_id"])
    stay = search.search_stays(db, city=CITY, check_in=DAY, check_out="2027-01-18", guests=2,
                               max_price_per_night_rupees=None, min_rating=None,
                               sort_by="price", limit=1, now=now)["results"][0]
    s = book(db, now, trip_id, stay["quote_id"])
    acts = search.search_activities(db, city=CITY, date=DAY, participants=2, category=None,
                                    max_price_rupees=None, sort_by="time", limit=20,
                                    now=now)["results"]
    act = acts[-1]                                    # the latest one on the arrival day
    assert _start(act).hour >= 16, act["starts"]      # during the stay (check-in 14:00)
    a = book(db, now, trip_id, act["quote_id"])
    return trip_id, f, s, a, _start(act)


def _swap_flight(db, now, trip_id, f, act_start):
    """Cancel the flight, then repair it with a same-day replacement that still lands, even
    4 hours late, at least an hour before the activity: the repair closes the disruption."""
    brk(db, now, trip_id, f)
    opts = disruptions.find_repairs(db, trip_id, now)["repairs"][0]["options"]
    pick = next(o for o in opts if _end(o["when"]).date().isoformat() == DAY
                and (act_start - _end(o["when"])).total_seconds() >= 5 * 3600)
    p = preview(db, now, trip_id, f, "change", pick["quote_id"])
    rid, _ = approve(db, now, trip_id, p["preview_id"], "change")
    assert db.get(Receipt, rid).payload.get("disruptions_closed")
    return db.get(Receipt, rid).booking_id


def _assert_stay_break_flags_activity(db, now, trip_id, s, a):
    rid, _ = brk(db, now, trip_id, s, "stay_unavailable")
    stay_d = db.scalar(select(Disruption).where(
        Disruption.details["booking_id"].astext == s))
    act_item = item_of(db, a).id

    at_risk = db.get(Receipt, rid).payload["at_risk"]
    assert [x["item_id"] for x in at_risk] == [act_item], at_risk
    assert "unavailable" in at_risk[0]["reason"]

    out = disruptions.find_repairs(db, trip_id, now)
    kinds = [x["kind"] for x in out["repairs"]]
    assert kinds == ["stay", "activity"], kinds
    assert all(x["disruption_id"] == stay_d.id for x in out["repairs"])
    entry = next(d for d in out["open_disruptions"] if d["disruption_id"] == stay_d.id)
    assert [x["item_id"] for x in entry["at_risk"]] == [act_item]


def test_control_stay_and_activity_only(db, now):
    trip_id, _, s, a, _ = _trip(db, now, with_flight=False)
    _assert_stay_break_flags_activity(db, now, trip_id, s, a)


def test_no_other_disruption_with_a_same_day_flight(db, now):
    trip_id, f, s, a, _ = _trip(db, now)
    _assert_stay_break_flags_activity(db, now, trip_id, s, a)


def test_a_after_a_closed_flight_disruption(db, now):
    trip_id, f, s, a, start = _trip(db, now)
    _swap_flight(db, now, trip_id, f, start)
    _assert_stay_break_flags_activity(db, now, trip_id, s, a)


def test_b_while_a_delay_is_open(db, now):
    trip_id, f, s, a, _ = _trip(db, now)
    brk(db, now, trip_id, f, "flight_delayed", 4)
    _assert_stay_break_flags_activity(db, now, trip_id, s, a)


def test_c_closed_flight_disruption_then_a_delay_on_the_new_flight(db, now):
    """The live retest exactly: swap the flight, delay the new one 4 hours, break the stay."""
    trip_id, f, s, a, start = _trip(db, now)
    new_f = _swap_flight(db, now, trip_id, f, start)
    rid, _ = brk(db, now, trip_id, new_f, "flight_delayed", 4)
    assert db.get(Receipt, rid).payload["at_risk"] == []       # the delay puts nothing at risk
    _assert_stay_break_flags_activity(db, now, trip_id, s, a)


@pytest.mark.parametrize("order", ["delay_first", "stay_first"])
def test_the_delay_never_claims_the_activity(db, now, order):
    trip_id, f, s, a, _ = _trip(db, now)
    steps = [lambda: brk(db, now, trip_id, f, "flight_delayed", 4),
             lambda: brk(db, now, trip_id, s, "stay_unavailable")]
    for step in (steps if order == "delay_first" else steps[::-1]):
        step()
    out = disruptions.find_repairs(db, trip_id, now)
    delay_d = db.scalar(select(Disruption).where(
        Disruption.details["booking_id"].astext == f))
    entry = next(d for d in out["open_disruptions"] if d["disruption_id"] == delay_d.id)
    assert entry["at_risk"] == []
    act = next(x for x in out["repairs"] if x["kind"] == "activity")
    assert act["disruption_id"] != delay_d.id
