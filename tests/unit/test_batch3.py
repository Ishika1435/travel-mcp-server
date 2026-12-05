"""Fix batch 3 (D44), from an outside test of the live v0.6.3 server: late arrivals, repair
order, a second different delay, the disruption that owns an at-risk item, the warning's
figure, and wording."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy import func, select

from receipts.config import IST
from receipts.domain import booking, disruptions, search
from receipts.domain.formatting import inr
from receipts.domain.itinerary import is_late_arrival, lands_for_stay
from receipts.domain.policy import REGRET_WINDOW, refund_for
from receipts.domain.search import _left
from receipts.errors import DomainError
from receipts.models import Disruption, Preview, Receipt
from test_disruptions import (
    approve, book, brk, item_of, new_trip, preview, story,
)

CHECK_IN = datetime(2027, 3, 15, 14, 0, tzinfo=IST)


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2027, 3, day, hour, minute, tzinfo=IST)


def disruption_of(db, booking_id):
    return db.scalar(select(Disruption).where(
        Disruption.details["booking_id"].astext == booking_id))


# --- 1. late arrivals: before 06:00 the next morning is covered; 06:00 itself counts -----


@pytest.mark.parametrize("lands,covered", [
    (at(16, 0, 35), True), (at(16, 5, 59), True), (at(16, 6, 0), True), (at(16, 6, 1), False),
])
def test_the_06_00_boundary(lands, covered):
    assert is_late_arrival(lands, CHECK_IN) is covered
    assert lands_for_stay(lands, CHECK_IN) is covered


def _search_del_bom(db, now, title):
    res = search.search_flights(db, origin="DEL", destination="BOM", date="2027-03-15",
                                passengers=2, max_price_rupees=None, sort_by="departure",
                                limit=20, now=now)["results"]
    return next(r for r in res if r["flight"].endswith(title))


def test_ij319_replacement_landing_00_35_keeps_the_stay(db, now):
    """The live case: a 15 Mar flight cancelled and replaced by IJ319 (15 Mar 22:30 to
    16 Mar 00:35). DS318 (lands 21:35) is the original, so IJ319 is among the 3 closest."""
    trip_id = new_trip(db, now)
    f = book(db, now, trip_id, _search_del_bom(db, now, "DS318")["quote_id"])
    stay = search.search_stays(db, city="BOM", check_in="2027-03-15", check_out="2027-03-17",
                               guests=2, max_price_per_night_rupees=None, min_rating=None,
                               sort_by="price", limit=1, now=now)["results"][0]
    s = book(db, now, trip_id, stay["quote_id"])
    brk(db, now, trip_id, f)

    out = disruptions.find_repairs(db, trip_id, now)
    root = out["repairs"][0]
    assert root["kind"] == "flight"
    ij = next(o for o in root["options"] if "IJ319" in o["what"])
    assert "late check-in" in ij["note"] and "16 Mar 2027, 00:35" in ij["note"]
    assert "night of Mon 15 Mar 2027" in ij["note"]

    p = preview(db, now, trip_id, f, "change", ij["quote_id"])
    approve(db, now, trip_id, p["preview_id"], "change")
    after = disruptions.find_repairs(db, trip_id, now)
    assert not [x for x in after["repairs"] if x["kind"] == "stay"]   # no check-in shift
    assert item_of(db, s).depends_on is not None                       # IJ319 is its parent


# --- 2 and 4: each at-risk item belongs to the disruption that caused it; repair order ---


def test_two_disruptions_each_own_their_at_risk_items(db, now):
    trip_id, f, s, a = story(db, now)
    brk(db, now, trip_id, s, "stay_unavailable")
    delay_rid, _ = brk(db, now, trip_id, f, "flight_delayed", 2)
    stay_d, delay_d = disruption_of(db, s), disruption_of(db, f)

    assert db.get(Receipt, delay_rid).payload["at_risk"] == []        # not the stay's reason
    out = disruptions.find_repairs(db, trip_id, now)
    by_id = {d["disruption_id"]: d for d in out["open_disruptions"]}
    assert by_id[delay_d.id]["at_risk"] == []
    assert [r["item_id"] for r in by_id[stay_d.id]["at_risk"]] == [item_of(db, a).id]
    assert "unavailable" in by_id[stay_d.id]["at_risk"][0]["reason"]

    steps = {x["kind"]: x for x in out["repairs"]}
    assert steps["activity"]["disruption_id"] == stay_d.id
    assert steps["stay"]["disruption_id"] == stay_d.id


def test_repair_order_puts_the_stay_before_its_activity(db, now):
    """The live report: flight, then activity, then stay. A stay must come first."""
    trip_id, f, s, a = story(db, now)
    brk(db, now, trip_id, f, "flight_delayed", 2)     # the delay is recorded first
    brk(db, now, trip_id, s, "stay_unavailable")
    out = disruptions.find_repairs(db, trip_id, now)
    kinds = [x["kind"] for x in out["repairs"]]
    assert kinds.index("stay") < kinds.index("activity")
    assert [x["step"] for x in out["repairs"]] == list(range(1, len(kinds) + 1))


def test_long_delay_order_is_flight_stay_activity(db, now):
    trip_id, f, s, a = story(db, now)
    brk(db, now, trip_id, f, "flight_delayed", 24)
    kinds = [x["kind"] for x in disruptions.find_repairs(db, trip_id, now)["repairs"]]
    assert kinds == ["flight", "stay", "activity"]


# --- 3. a second, different delay is refused -------------------------------------------


def test_same_delay_is_a_duplicate_and_a_different_one_is_refused(db, now):
    trip_id, f, s, a = story(db, now)
    rid, _ = brk(db, now, trip_id, f, "flight_delayed", 4)
    again, dup = brk(db, now, trip_id, f, "flight_delayed", 4)
    assert dup is True and again == rid
    before = db.scalar(select(func.count()).select_from(Disruption))
    with pytest.raises(DomainError) as e:
        brk(db, now, trip_id, f, "flight_delayed", 2)
    assert e.value.message.startswith(
        "This flight is already delayed by 4 hours. A second, different delay cannot be added. "
        "Use the existing disruption")
    assert "reset the trip" in e.value.message
    assert db.scalar(select(func.count()).select_from(Disruption)) == before
    with pytest.raises(DomainError, match="delay hours"):            # out of range says so
        brk(db, now, trip_id, f, "flight_delayed", 30)


# --- 5. the warning's figure comes from refund_for --------------------------------------


def test_warning_figure_is_the_policy_refund(db, now):
    trip_id = new_trip(db, now)
    q = search.search_flights(db, origin="BOM", destination="DEL", date="2026-12-01",
                              passengers=2, max_price_rupees=None, sort_by="price", limit=1,
                              now=now)["results"][0]
    out = booking.request_confirmation(db, trip_id=trip_id, quote_id=q["quote_id"], now=now)
    c = db.get(Preview, out["confirmation_id"])
    starts = datetime.strptime(out["details"]["starts"], "%d %b %Y, %H:%M IST").replace(tzinfo=IST)
    r = refund_for(c.payload["price_paise"], starts, now + REGRET_WINDOW)
    assert f"refunds only {inr(r.paise)} ({r.percent}%)" in out["warning"]


# --- 6. wording ---------------------------------------------------------------------------


@pytest.mark.parametrize("n,noun,text", [
    (1, "seats", "only 1 seat left"), (2, "seats", "only 2 seats left"),
    (40, "seats", "40 seats left"), (1, "rooms", "only 1 room left"),
    (1, "spots", "only 1 spot left"),
])
def test_left_wording(n, noun, text):
    assert _left(n, noun) == text


def test_cancel_preview_far_ahead_says_about_n_days(db, now):
    trip_id, f, s, a = story(db, now)
    later = now + timedelta(hours=2)                  # past the regret window
    p = preview(db, later, trip_id, f)
    assert p["refund_reason"].startswith("It starts in about ")
    assert " days, so the refund is full" in p["refund_reason"]
