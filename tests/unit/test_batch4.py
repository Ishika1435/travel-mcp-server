"""Batch 4 (D46): compare_options and split_costs. Both read only."""

from __future__ import annotations

import random
from datetime import datetime, timedelta
from fractions import Fraction

import pytest
from mcp import Client
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from receipts.config import IST
from receipts.domain import changes, compare, costs, search, trips
from receipts.domain.ledger import totals
from receipts.errors import DomainError
from receipts.models import (
    Booking, LedgerEntry, Preview, Quote, QuoteLine, Receipt, Trip, TripItem,
)
from twostep import confirm_and_book

FAR = "2027-03-15"


def opt(i, name, price, starts, ends, rating=None, kind="activity"):
    return compare.Option(index=i, quote_id=f"q_{name}", kind=kind, name=name, what=name,
                          price=price, starts=starts, ends=ends, rating=rating,
                          expires=starts)


def t(day, h, m=0):
    return datetime(2027, 3, day, h, m, tzinfo=IST)


# --- compare_options: the score, without a database ------------------------------------


def test_weights_are_rescaled_to_the_kind():
    w = compare.weights_for("flight", "balanced")
    assert set(w) == {"price", "time", "budget"} and abs(sum(w.values()) - 1) < 1e-12
    assert abs(w["price"] - 0.40 / 0.75) < 1e-12
    assert set(compare.weights_for("stay", "best_rated")) == {"price", "rating", "budget"}
    assert set(compare.weights_for("activity", "cheapest")) == {"price", "time", "rating",
                                                                "budget"}


def test_budget_flip_and_explanation_from_real_figures():
    a = opt(0, "Spice walk", 100000, t(16, 15), t(16, 17), 4.0)
    b = opt(1, "Fort tour", 200000, t(16, 9), t(16, 12), 4.8)
    remaining = 150000
    for o in (a, b):
        o.over_by = max(0, o.price - remaining)
    ranked = compare.rank([a, b], "balanced", remaining)
    assert [o.name for o in ranked] == ["Spice walk", "Fort tour"]
    assert ranked[0].score == pytest.approx(50.0) and ranked[1].score == pytest.approx(50.0)
    wins = compare.runner_up_wins_if([a, b], "balanced", remaining)
    assert wins.startswith("The runner-up wins if you can spend ₹500 more")
    assert "if the earliest time matters most, or if rating matters most (it costs ₹1,000 " \
           "more, starts 6 h earlier, is rated 4.8 against 4)" in wins       # D47: once
    text = compare.explanation(ranked[0], [a, b], wins)
    assert text.startswith("Spice walk is the best pick: cheapest at ₹1,000 and within the "
                           "remaining budget. The runner-up wins if you can spend ₹500 more")


def test_late_arrival_flag_and_flip():
    a = opt(0, "MW101", 500000, t(15, 22), t(16, 7), kind="flight")
    b = opt(1, "IJ319", 600000, t(15, 22, 30), t(16, 0, 35), kind="flight")
    b.late = True
    ranked = compare.rank([a, b], "earliest", 10**9)
    assert ranked[0].name == "MW101" and ranked[1].parts["time"] == 0
    wins = compare.runner_up_wins_if([a, b], "earliest", 10**9)
    assert "if arriving after midnight is fine (it lands at 00:35)" in wins
    assert compare._flags(b) == ["lands at 00:35, late check-in needed"]


def test_ranking_is_deterministic_and_ties_go_to_price_then_order():
    a = opt(0, "A", 1000, t(16, 9), t(16, 10), 4.0)
    b = opt(1, "B", 1000, t(16, 9), t(16, 10), 4.0)
    for _ in range(3):
        assert [o.name for o in compare.rank([a, b], "balanced", 5000)] == ["A", "B"]
    b0, a1 = opt(0, "B", 1000, t(16, 9), t(16, 10), 4.0), opt(1, "A", 1000, t(16, 9), t(16, 10), 4.0)
    assert [o.name for o in compare.rank([b0, a1], "balanced", 5000)] == ["B", "A"]  # order given


def test_nothing_flips_says_so():
    a = opt(0, "A", 1000, t(16, 9), t(16, 10), 4.8)
    b = opt(1, "B", 2000, t(16, 12), t(16, 13), 4.0)
    wins = compare.runner_up_wins_if([a, b], "balanced", 10**9)
    assert wins.startswith("The runner-up doesn't win under any priority")
    assert "it costs ₹10 more" in wins


# --- compare_options against the database ---------------------------------------------


def new_trip(db, now, budget=500000):
    rid = trips.create(db, budget_rupees=budget, travellers=1, home_city=None, label="b4",
                       preferences=None, now=now)
    return db.get(Receipt, rid).trip_id


def flight_quotes(db, now, n=3, origin="DEL", dest="BOM", date=FAR):
    res = search.search_flights(db, origin=origin, destination=dest, date=date, passengers=1,
                                max_price_rupees=None, sort_by="departure", limit=20,
                                now=now)["results"]
    return res[:n]


def counts(db):
    return [db.scalar(select(func.count()).select_from(m))
            for m in (Booking, Receipt, LedgerEntry, Quote, Preview, TripItem)]


def test_compare_ranks_reads_only_and_is_repeatable(db, now):
    trip_id = new_trip(db, now)
    qs = flight_quotes(db, now, 4)
    before = counts(db)
    args = dict(trip_id=trip_id, quote_ids=[q["quote_id"] for q in qs], priority=None, now=now)
    out = compare.compare(db, **args)
    assert counts(db) == before
    assert compare.compare(db, **args) == out
    assert out["ok"] and out["kind"] == "flight" and out["priority"] == "balanced"
    scores = [r["score"] for r in out["ranked"]]
    assert len(scores) == 4 and scores[1:] == sorted(scores[1:], reverse=True)
    assert not any(f.startswith("lands at") for f in out["ranked"][0]["flags"])  # D47
    assert set(out["ranked"][0]["breakdown"]) == {"price", "time", "budget"}
    assert out["best"]["quote_id"] == out["ranked"][0]["quote_id"]
    assert out["runner_up"]["quote_id"] == out["ranked"][1]["quote_id"]
    assert out["explanation"].endswith(out["runner_up_wins_if"])
    assert "Nothing" in out["changed"]
    cheapest = compare.compare(db, **{**args, "priority": "cheapest"})
    prices = {q["quote_id"]: q["quoted_price_inr"] for q in qs}
    assert prices[cheapest["best"]["quote_id"]] == min(prices.values())


def test_compare_flags_ij319_and_over_budget(db, now):
    qs = flight_quotes(db, now, 4)
    trip_id = new_trip(db, now, budget=min(q["quoted_price_inr"] for q in qs))
    out = compare.compare(db, trip_id=trip_id, quote_ids=[q["quote_id"] for q in qs],
                          priority="balanced", now=now)
    ij = next(r for r in out["ranked"] if "IJ319" in r["what"])
    assert "lands at 00:35, late check-in needed" in ij["flags"]
    over = [r for r in out["ranked"] if not r["fits_budget"]]
    assert over and all(any(f.startswith("over the remaining budget by ₹") for f in r["flags"])
                        for r in over)


def test_compare_stays_use_rating(db, now):
    trip_id = new_trip(db, now)
    res = search.search_stays(db, city="GOI", check_in=FAR, check_out="2027-03-17", guests=2,
                              max_price_per_night_rupees=None, min_rating=None,
                              sort_by="price", limit=3, now=now)["results"]
    out = compare.compare(db, trip_id=trip_id, quote_ids=[r["quote_id"] for r in res],
                          priority="best_rated", now=now)
    for r in out["ranked"]:
        assert set(r["breakdown"]) == {"price", "rating", "budget"} and "rating" in r
    assert out["ranked"][0]["breakdown"]["rating"]["weight"] == round(0.7 / 0.9, 3)


@pytest.mark.parametrize("case", ["one", "six", "duplicate", "unknown", "expired", "mixed",
                                  "priority", "trip", "not_a_list"])
def test_compare_errors_in_plain_words(db, now, case):
    trip_id = new_trip(db, now)
    qs = [q["quote_id"] for q in flight_quotes(db, now, 2)]
    when = now
    args = dict(trip_id=trip_id, quote_ids=qs, priority="balanced")
    if case == "one":
        args["quote_ids"], want = qs[:1], "needs 2 to 5 quote_ids; got 1"
    elif case == "six":
        args["quote_ids"], want = [f"q_{i}" for i in range(6)], "needs 2 to 5 quote_ids; got 6"
    elif case == "duplicate":
        args["quote_ids"], want = [qs[0], qs[0]], "listed twice"
    elif case == "unknown":
        args["quote_ids"], want = [qs[0], "q_doesnotexist"], "don't recognise the quote_id"
    elif case == "expired":
        when, want = now + timedelta(minutes=16), "expired"
    elif case == "mixed":
        stay = search.search_stays(db, city="BOM", check_in=FAR, check_out="2027-03-16",
                                   guests=1, max_price_per_night_rupees=None, min_rating=None,
                                   sort_by="price", limit=1, now=now)["results"][0]
        args["quote_ids"], want = [qs[0], stay["quote_id"]], "flights and stays"
    elif case == "priority":
        args["priority"], want = "fastest", "priority"
    elif case == "trip":
        args["trip_id"], want = "trp_doesnotexist", "can't find trip"
    else:
        args["quote_ids"], want = "q_abc", "must be a list"
    with pytest.raises(DomainError, match=want) as e:
        compare.compare(db, now=when, **args)
    assert len(e.value.alternatives) == 2
    assert "Traceback" not in e.value.message


# --- split_costs: rounding, without a database ------------------------------------------


@pytest.mark.parametrize("total,weights,want", [
    (100100, [1, 1, 1], [33400, 33400, 33300]),       # ₹1,001 between 3
    (100000, [2, 1, 1], [50000, 25000, 25000]),
    (100150, [1, 1, 1], [33384, 33383, 33383]),       # paise: unit becomes one paisa
    (0, [1, 1], [0, 0]),
    (700, [1, 1, 1, 1, 1, 1, 1, 1, 1], [100] * 7 + [0, 0]),
])
def test_allocate_examples(total, weights, want):
    got = costs.allocate(total, [Fraction(w) for w in weights])
    assert got == want and sum(got) == total


def test_allocate_always_sums_exactly_and_stays_within_one_unit():
    rnd = random.Random(46)
    for _ in range(2000):
        total = rnd.choice([rnd.randrange(0, 10**8) * 100, rnd.randrange(0, 10**8)])
        weights = [Fraction(str(round(rnd.uniform(0.1, 10), 2)))
                   for _ in range(rnd.randint(2, 9))]
        got = costs.allocate(total, weights)
        unit = 100 if total % 100 == 0 else 1
        assert sum(got) == total
        exact = [Fraction(total) * w / sum(weights) for w in weights]
        assert all(abs(g - e) < unit for g, e in zip(got, exact))


# --- split_costs against the database --------------------------------------------------


def _book(db, now, trip_id, q):
    rid, _ = confirm_and_book(db, trip_id=trip_id, quote_id=q["quote_id"], now=now)
    return db.get(Receipt, rid).booking_id


def _share_total(out):
    return sum(round(p["share_inr"] * 100) for p in out["people"])


def test_shares_sum_to_the_ledger_net_with_refunds_and_odd_amounts(db, now):
    trip_id = new_trip(db, now)
    near = search.search_flights(db, origin="BOM", destination="DEL", date="2026-12-01",
                                 passengers=1, max_price_rupees=None, sort_by="price",
                                 limit=3, now=now)["results"]
    ids = [_book(db, now, trip_id, q) for q in near[:3]]
    later = now + timedelta(hours=2)               # past the regret window: a 50% refund
    p = changes.preview(db, trip_id=trip_id, booking_id=ids[0], action="cancel",
                        new_quote_id=None, now=later)
    changes.approve(db, trip_id=trip_id, preview_id=p["preview_id"], action="cancel", now=later)
    tot = totals(db, trip_id)
    assert tot.refunded_paise > 0
    for people, shares in [(3, None), (["Asha", "Ravi"], [2, 1]), (7, None),
                           (["A", "B", "C", "D"], [1.5, 1, 1, 0.25])]:
        out = costs.split(db, trip_id=trip_id, people=people, shares=shares)
        assert _share_total(out) == tot.net_paise, (people, shares)
        for item in out["items"]:
            net = int(item["net"].replace("₹", "").replace(",", "").replace(".", "")) * (
                1 if "." in item["net"] else 100)
            got = sum(int(v.replace("₹", "").replace(",", "").replace(".", "")) * (
                1 if "." in v else 100) for v in item["shares"].values())
            assert got == net
        assert out["trip_total"] == out["net_spend"]


def test_split_reads_only_and_keeps_no_names(db, now):
    trip_id = new_trip(db, now)
    _book(db, now, trip_id, flight_quotes(db, now, 1)[0])
    before = counts(db)
    out = costs.split(db, trip_id=trip_id, people=["Zebediah Quux", "Ravi"], shares=None)
    db.flush()
    assert counts(db) == before and out["ok"]
    assert [p["name"] for p in out["people"]] == ["Zebediah Quux", "Ravi"]
    assert "Names are not stored" in out["changed"]


@pytest.mark.parametrize("people,shares,want", [
    (1, None, "from 2 to 9; got 1"),
    (10, None, "from 2 to 9; got 10"),
    (["Asha"], None, "2 to 9 names; got 1"),
    ([f"P{i}" for i in range(10)], None, "2 to 9 names; got 10"),
    (["Asha", "  "], None, "is empty"),
    (["Asha", "x" * 41], None, "longer than 40"),
    (["Asha", "asha"], None, "listed twice"),
    ("Asha and Ravi", None, "a list of 2 to 9 short names"),
    (True, None, "a list of 2 to 9 short names"),
    (2, [1], "list of 2 numbers"),
    (2, [1, 0], "above 0"),
    (2, [1, -2], "above 0"),
    (2, [1, float("inf")], "above 0"),
    (2, [1, True], "above 0"),
    (2, [1, 5000], "up to 1000"),
])
def test_split_errors_in_plain_words(db, now, people, shares, want):
    trip_id = new_trip(db, now)
    with pytest.raises(DomainError, match=want) as e:
        costs.split(db, trip_id=trip_id, people=people, shares=shares)
    assert len(e.value.alternatives) == 2


def test_split_unknown_trip(db):
    with pytest.raises(DomainError, match="can't find trip"):
        costs.split(db, trip_id="trp_doesnotexist", people=2, shares=None)


# --- through the MCP layer ---------------------------------------------------------------


async def test_tools_are_listed_read_only_with_clear_descriptions():
    from receipts.server import INSTRUCTIONS, mcp

    async with Client(mcp) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    # D51, D52: + search_transfers, destination_info, plan_trip, set_contact_email;
    # D55, D57: + book_trip, cancel_trip, get_itinerary, resend_confirmation
    # D58: + search_trains, search_buses, search_cabs, compare_modes_route
    assert len(tools) == 30
    for name in ("search_trains", "search_buses", "search_cabs", "compare_modes_route"):
        assert name in tools and name in INSTRUCTIONS, name
        assert tools[name].annotations.read_only_hint is True, name
    for name in ("book_trip", "cancel_trip", "get_itinerary", "resend_confirmation"):
        assert name in tools and name in INSTRUCTIONS, name
    assert tools["get_itinerary"].annotations.read_only_hint is True
    for name in ("compare_options", "split_costs"):
        assert tools[name].annotations.read_only_hint is True, name
    d = tools["compare_options"].description
    assert "after a search" in d and "always give them the reason" in d and "explanation" in d
    assert "late check-in" in d and "search again" in d
    assert "names are not stored" in tools["split_costs"].description
    assert "compare_options" in INSTRUCTIONS and "split_costs" in INSTRUCTIONS


async def test_wrong_types_are_plain_errors():
    from receipts.server import mcp

    async with Client(mcp) as client:
        out = (await client.call_tool("split_costs", {"trip_id": "trp_x",
                                                      "people": {"a": 1}})).structured_content
    assert out["ok"] is False and "split_costs didn't run" in out["error"]
