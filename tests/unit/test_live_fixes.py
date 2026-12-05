"""Fixes from an independent live test of v0.6.3: late arrivals keep the check-in night,
a plain warning at step 1 for anything starting within 48 hours, and readable times."""

from __future__ import annotations

import math
from datetime import datetime, timedelta

import pytest
from mcp import Client

from receipts.config import IST
from receipts.domain import booking, disruptions, search
from receipts.domain.itinerary import first_night, is_late_arrival, lands_for_stay
from receipts.domain.policy import refund_for, regret_refund
from receipts.models import Receipt
from test_disruptions import DAY, arrives, book, brk, flights, item_of, new_trip

CHECK_IN = datetime(2027, 1, 15, 14, 0, tzinfo=IST)


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2027, 1, day, hour, minute, tzinfo=IST)


# --- 1. late arrivals ----------------------------------------------------------------


@pytest.mark.parametrize("lands,late,serves", [
    (at(14, 22), False, True),       # the day before
    (at(15, 23, 30), False, True),   # the check-in day
    (at(16, 0, 0), True, True),      # midnight
    (at(16, 1, 30), True, True),
    (at(16, 6, 0), True, True),      # 06:00 still counts
    (at(16, 6, 1), False, False),    # after that, the first night is lost
    (at(17, 2, 0), False, False),    # two nights later
])
def test_late_arrival_window(lands, late, serves):
    assert is_late_arrival(lands, CHECK_IN) is late
    assert lands_for_stay(lands, CHECK_IN) is serves


def test_first_night_for_an_arrival():
    assert first_night(at(16, 1, 30)).isoformat() == "2027-01-15"
    assert first_night(at(16, 6, 1)).isoformat() == "2027-01-16"
    assert first_night(at(16, 9, 0)).isoformat() == "2027-01-16"


def _trip_with_stay(db, now):
    """A BOM->GOI flight landing on 15 Jan after 07:00, a stay 15-18 Jan, an activity 16 Jan."""
    trip_id = new_trip(db, now)
    f = next(r for r in flights(db, now)
             if arrives(r).date().isoformat() == DAY and 7 <= arrives(r).hour < 18)
    fid = book(db, now, trip_id, f["quote_id"])
    stay = search.search_stays(db, city="GOI", check_in=DAY, check_out="2027-01-18", guests=2,
                               max_price_per_night_rupees=None, min_rating=None,
                               sort_by="price", limit=1, now=now)["results"][0]
    sid = book(db, now, trip_id, stay["quote_id"])
    act = next(r for r in search.search_activities(
        db, city="GOI", date="2027-01-16", participants=2, category=None,
        max_price_rupees=None, sort_by="time", limit=20, now=now)["results"]
        if r["starts"].split(", ")[1] >= "08:00")
    book(db, now, trip_id, act["quote_id"])
    return trip_id, fid, sid, arrives(f)


def _delay_to(lands: datetime, target: datetime) -> int:
    return math.ceil((target - lands) / timedelta(hours=1))


def test_landing_after_midnight_keeps_the_stay_and_says_late_check_in(db, now):
    trip_id, fid, sid, lands = _trip_with_stay(db, now)
    hours = _delay_to(lands, at(16, 1, 0))           # now lands 16 Jan, 01:00-01:59
    rid, _ = brk(db, now, trip_id, fid, "flight_delayed", hours)
    assert db.get(Receipt, rid).payload["at_risk"] == []

    out = disruptions.find_repairs(db, trip_id, now)
    assert out["repairs"] == []                       # no offer to shift check-in
    assert "need no action" in out["message"]
    stay_label = item_of(db, sid).label
    note = out["notes"][0]
    assert stay_label in note and "late check-in" in note
    assert "night of Fri 15 Jan 2027 is still needed" in note
    assert out["open_disruptions"][0]["notes"] == [note]
    assert "late check-in" in out["next_step"]


def test_landing_after_06_00_still_offers_to_move_check_in(db, now):
    trip_id, fid, sid, lands = _trip_with_stay(db, now)
    hours = _delay_to(lands, at(16, 7, 0))           # now lands 16 Jan, 07:00-07:59
    brk(db, now, trip_id, fid, "flight_delayed", hours)
    out = disruptions.find_repairs(db, trip_id, now)
    stay = next(x for x in out["repairs"] if x["kind"] == "stay")
    assert stay["status"] == "needs repair" and "after the check-in day" in stay["why"]
    assert stay["options"] and all(o["when"].startswith("16 Jan 2027") for o in stay["options"])
    assert "notes" not in out


# --- 2. the step 1 warning -------------------------------------------------------------


def _confirm(db, now, date):
    trip_id = new_trip(db, now)
    q = search.search_flights(db, origin="BOM", destination="DEL", date=date, passengers=2,
                              max_price_rupees=None, sort_by="departure", limit=1,
                              now=now)["results"][0]
    return booking.request_confirmation(db, trip_id=trip_id, quote_id=q["quote_id"], now=now)


def test_step_one_warns_when_it_starts_within_48_hours(db, now):
    out = _confirm(db, now, "2026-12-01")
    assert out["cancellation"]["starts_within_48_hours"] is True
    assert out["warning"].startswith(
        "This starts within 48 hours: after the first 60 minutes, cancelling refunds only ₹")
    assert out["warning"].endswith("(50%), and nothing once it has started.")
    assert out["next_step"].startswith("Say the warning to the user first")


def test_no_warning_when_it_starts_later(db, now):
    out = _confirm(db, now, "2027-01-15")
    assert "warning" not in out
    assert not out["next_step"].startswith("Say the warning")


def test_warning_without_a_regret_window_and_within_the_hour(now):
    no_window = {"starts_within_48_hours": True, "basis": "standard 48-hour policy"}
    w = booking.soon_warning(no_window, 1234500, now + timedelta(hours=5), now)
    assert "regret window isn't available" in w and "refunds only ₹6,172 (50%)" in w
    window = {"starts_within_48_hours": True, "basis": "regret window: full refund ..."}
    w = booking.soon_warning(window, 1234500, now + timedelta(minutes=40), now)
    assert w.startswith("This starts within the hour") and "50%" not in w
    far = {"starts_within_48_hours": False, "basis": "standard 48-hour policy"}
    assert booking.soon_warning(far, 1234500, now + timedelta(days=9), now) is None


async def test_book_item_description_says_to_give_the_warning():
    from receipts.server import mcp

    async with Client(mcp) as client:
        d = {t.name: t for t in (await client.list_tools()).tools}["book_item"].description
    assert "warning" in d and "before asking for the yes" in d


# --- 3. wording -------------------------------------------------------------------------


@pytest.mark.parametrize("hours,text", [
    (2450, "It starts in about 102 days, so the refund is full"),
    (73, "It starts in about 3 days"),
    (72, "It starts in 72 hours, so the refund is full"),
    (48, "It starts in 48 hours, so the refund is full"),
    (47.5, "It starts in 47 hours (under 48 hours)"),
    (1, "It starts in 1 hour (under 48 hours)"),
    (0.5, "It starts in less than an hour"),
])
def test_starts_in_is_readable(hours, text):
    start = datetime(2027, 1, 15, 12, 0, tzinfo=IST)
    assert refund_for(1234500, start, start - timedelta(hours=hours)).reason.startswith(text)


@pytest.mark.parametrize("minutes,text", [
    (0, "Booked just now,"), (1, "Booked 1 minute ago,"), (25, "Booked 25 minutes ago,"),
])
def test_booked_ago_is_readable(minutes, text):
    t = datetime(2027, 1, 15, 12, 0, tzinfo=IST)
    assert regret_refund(100000, t, t + timedelta(minutes=minutes)).reason.startswith(text)
