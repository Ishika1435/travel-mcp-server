"""Batch 5 (D47): compare_options offers only the priorities a kind has, and a late-arrival
flight does not go first when an unflagged option within budget costs at most 30% more."""

from __future__ import annotations

import random
from datetime import datetime, timedelta

import pytest

from receipts.config import IST
from receipts.domain import compare, search, trips
from receipts.models import Receipt

INF = 10**9


def t(day, h, m=0):
    return datetime(2027, 3, day, h, m, tzinfo=IST)


def opt(i, name, price, starts, ends, rating=None, kind="flight", late=False):
    o = compare.Option(index=i, quote_id=f"q_{name}", kind=kind, name=name, what=name,
                       price=price, starts=starts, ends=ends, rating=rating, expires=starts)
    o.late = late
    return o


def ij319():
    return opt(0, "IJ319", 483500, t(15, 22, 30), t(16, 0, 35), late=True)


def ds317(price=574800):
    return opt(1, "DS317", price, t(15, 10, 5), t(15, 12, 10))


def pick(opts, priority, remaining=INF):
    """What compare() does with the options, without a database."""
    for o in opts:
        o.over_by = max(0, o.price - remaining)
    by_score = compare.rank(opts, priority, remaining)
    ranked = compare.choose(opts, priority, remaining)
    passed = by_score[0] if by_score[0].quote_id != ranked[0].quote_id else None
    wins = compare.runner_up_wins_if(opts, priority, remaining)
    text = compare.explanation(ranked[0], opts, wins, passed_over=passed, priority=priority,
                               remaining=remaining)
    return ranked, wins, text


# --- 1. only the priorities a kind has ------------------------------------------------


def test_which_priorities_apply_to_each_kind():
    assert [p for p in compare.PRIORITIES if compare.applies(p, "flight")] == \
        ["balanced", "cheapest", "earliest"]
    assert [p for p in compare.PRIORITIES if compare.applies(p, "stay")] == \
        ["balanced", "cheapest", "best_rated"]
    assert all(compare.applies(p, "activity") for p in compare.PRIORITIES)
    assert compare.priority_words("balanced", "flight") == "you weigh price and time together"
    assert compare.priority_words("balanced", "stay") == "you weigh price and rating together"
    assert compare.priority_words("balanced", "activity") == \
        "you weigh price, time and rating together"


def test_flights_never_say_rating():
    # Under 'best_rated' a flight's weights fall back to equal and B would come first, so the
    # old code said "if rating matters most". Flights have no rating: no other priority flips.
    a = opt(0, "A", 100000, t(15, 6), t(15, 20))
    b = opt(1, "B", 110000, t(15, 6), t(15, 11))
    c = opt(2, "C", 120000, t(15, 6), t(15, 8))
    opts = [a, b, c]
    assert compare.rank(opts, "best_rated", INF)[0].name == "B"
    ranked, wins, _ = pick(opts, "balanced")
    assert [o.name for o in ranked] == ["A", "B", "C"]
    assert "rating" not in wins
    assert wins.startswith("The runner-up doesn't win under any priority")


def test_stays_never_say_earliest():
    kw = dict(kind="stay")
    a = opt(0, "A", 100000, t(15, 14), t(16, 11), 3.0, **kw)
    b = opt(1, "B", 110000, t(15, 14), t(16, 11), 3.8, **kw)
    c = opt(2, "C", 120000, t(15, 14), t(16, 11), 4.0, **kw)
    opts = [a, b, c]
    assert compare.rank(opts, "earliest", INF)[0].name == "B"
    ranked, wins, _ = pick(opts, "balanced")
    assert [o.name for o in ranked] == ["A", "B", "C"]
    assert "earliest" not in wins and "time" not in wins
    assert wins.startswith("The runner-up doesn't win under any priority")


def test_stays_can_say_rating_and_balanced_names_price_and_rating():
    a = opt(0, "Cheap", 100000, t(15, 14), t(16, 11), 3.0, kind="stay")
    b = opt(1, "Nice", 200000, t(15, 14), t(16, 11), 4.8, kind="stay")
    _, wins, _ = pick([a, b], "cheapest")
    assert "if you weigh price and rating together" in wins or "if rating matters most" in wins
    assert "rating matters most (it costs ₹1,000 more, is rated 4.8 against 3)" in wins
    assert "time" not in wins


def test_activities_can_say_every_priority():
    a = opt(0, "Spice walk", 100000, t(16, 15), t(16, 17), 4.0, kind="activity")
    b = opt(1, "Fort tour", 200000, t(16, 9), t(16, 12), 4.8, kind="activity")
    _, wins, _ = pick([a, b], "balanced", 150000)
    assert wins == ("The runner-up wins if you can spend ₹500 more, or if the earliest time "
                    "matters most, or if rating matters most (it costs ₹1,000 more, starts "
                    "6 h earlier, is rated 4.8 against 4).")
    _, wins, _ = pick([a, b], "best_rated")
    assert "if you weigh price, time and rating together" in wins or "price matters" in wins


@pytest.mark.parametrize("kind,never", [("flight", "rating matters most"),
                                        ("stay", "the earliest time matters most")])
def test_random_options_never_offer_a_missing_priority(kind, never):
    rng = random.Random(47)
    for _ in range(400):
        opts = []
        for i in range(rng.randint(2, 5)):
            starts = t(15, rng.randint(0, 20), rng.choice((0, 30)))
            ends = starts + timedelta(hours=rng.randint(1, 4)) if kind == "flight" \
                else t(17, 11)
            o = opt(i, f"O{i}", rng.randint(20, 120) * 10000, starts, ends,
                    None if kind == "flight" else rng.randint(30, 50) / 10, kind=kind)
            o.late = kind == "flight" and ends.hour < 6
            opts.append(o)
        remaining = rng.choice((INF, 600000))
        for p in compare.PRIORITIES:
            _, wins, text = pick(opts, p, remaining)
            assert never not in wins and never not in text
            assert "\n" not in text


# --- 2. late arrival ------------------------------------------------------------------


def test_15_mar_balanced_ds317_goes_first_with_the_real_gap():
    ij, ds = ij319(), ds317()
    ranked, wins, text = pick([ij, ds], "balanced")
    assert [o.name for o in ranked] == ["DS317", "IJ319"]
    assert ranked[1].score > ranked[0].score          # scores unchanged; only the order moves
    assert text.startswith("DS317 is the best pick: the cheapest without a late arrival at "
                           "₹5,748")
    assert ("IJ319 is ₹913 cheaper but lands at 00:35 and needs a late check-in, so DS317 "
            "goes first at 19% more.") in text
    assert wins.startswith("The runner-up wins if arriving after midnight is fine (it lands "
                           "at 00:35)")
    assert text.endswith(wins)


def test_15_mar_earliest_ds317_wins_on_time():
    ranked, _, text = pick([ij319(), ds317()], "earliest")
    assert ranked[0].name == "DS317" and "late check-in" not in text.split(".")[0]


def test_15_mar_cheapest_keeps_ij319_with_the_warning_first():
    ranked, _, text = pick([ij319(), ds317()], "cheapest")
    assert ranked[0].name == "IJ319"
    first = text.split(". ")[0]
    assert first == ("IJ319 is the best pick: cheapest at ₹4,835, but it lands at 00:35 and "
                     "needs a late check-in")


def test_gap_of_exactly_30_percent_still_goes_first():
    ij = opt(0, "IJ", 100000, t(15, 22, 30), t(16, 0, 35), late=True)
    ok = opt(1, "OK", 130000, t(15, 10), t(15, 12))
    ranked, _, text = pick([ij, ok], "balanced")
    assert ranked[0].name == "OK" and "goes first at 30% more" in text


def test_gap_over_30_percent_keeps_the_late_flight_with_the_warning_first():
    ij = opt(0, "IJ", 100000, t(15, 22, 30), t(16, 0, 35), late=True)
    dear = opt(1, "DEAR", 131000, t(15, 10), t(15, 12))
    ranked, _, text = pick([ij, dear], "balanced")
    assert ranked[0].name == "IJ"
    assert text.startswith("IJ is the best pick: cheapest at ₹1,000, but it lands at 00:35 "
                           "and needs a late check-in.")
    assert ("The cheapest option without a late arrival, DEAR, costs ₹310 more (31%), above "
            "the 30% limit.") in text


def test_unflagged_option_over_budget_does_not_go_first():
    ij = opt(0, "IJ", 100000, t(15, 22, 30), t(16, 0, 35), late=True)
    ok = opt(1, "OK", 120000, t(15, 10), t(15, 12))
    ranked, _, text = pick([ij, ok], "balanced", remaining=110000)
    assert ranked[0].name == "IJ" and "needs a late check-in." in text.split(". ")[0] + "."
    assert "above the 30% limit" not in text and "goes first" not in text


def test_the_best_unflagged_option_by_score_goes_first():
    ij = opt(0, "IJ", 100000, t(15, 22, 30), t(16, 0, 35), late=True)
    early = opt(1, "EARLY", 125000, t(15, 6), t(15, 8))
    late_day = opt(2, "EVENING", 110000, t(15, 19), t(15, 21))
    ranked, _, _ = pick([ij, early, late_day], "balanced")
    by_score = [o.name for o in compare.rank([ij, early, late_day], "balanced", INF)]
    assert by_score[0] == "IJ"
    first_unflagged = next(n for n in by_score if n != "IJ")
    assert ranked[0].name == first_unflagged
    assert [o.name for o in ranked[1:]] == [n for n in by_score if n != first_unflagged]


def test_a_late_runner_up_says_it_wins_if_arriving_after_midnight_is_fine():
    ij = opt(0, "IJ", 100000, t(15, 22, 30), t(16, 0, 35), late=True)
    ok = opt(1, "OK", 110000, t(15, 10), t(15, 12))
    _, wins, _ = pick([ij, ok], "earliest")
    assert "if price matters most" in wins and "rating" not in wins


def test_explanation_is_one_paragraph_for_every_priority():
    for p in compare.PRIORITIES:
        _, _, text = pick([ij319(), ds317()], p, remaining=500000)
        assert "\n" not in text and "  " not in text and text.endswith(".")


# --- against the seeded data: Delhi to Mumbai, 15 Mar 2027 ----------------------------


def _ij_and_ds(db, now):
    res = search.search_flights(db, origin="DEL", destination="BOM", date="2027-03-15",
                                passengers=1, max_price_rupees=None, sort_by="price", limit=20,
                                now=now)["results"]
    ij = next(r for r in res if r["flight"].endswith("IJ319"))
    ds = next(r for r in res if r["flight"].endswith("DS317"))
    assert ij["arrives"].endswith("00:35 IST")
    return ij, ds


def _trip(db, now):
    rid = trips.create(db, budget_rupees=60000, travellers=1, home_city=None, label="b5",
                       preferences=None, now=now)
    return db.get(Receipt, rid).trip_id


def test_compare_options_15_mar_ij319_vs_ds317(db, now):
    ij, ds = _ij_and_ds(db, now)
    gap = ds["quoted_price_inr"] - ij["quoted_price_inr"]
    assert 0 < gap * 100 <= ij["quoted_price_inr"] * compare.LATE_GAP_PCT
    trip_id = _trip(db, now)
    ids = [ij["quote_id"], ds["quote_id"]]
    out = compare.compare(db, trip_id=trip_id, quote_ids=ids, priority="balanced", now=now)
    assert out["best"]["quote_id"] == ds["quote_id"]
    assert out["runner_up"]["quote_id"] == ij["quote_id"]
    assert [r["rank"] for r in out["ranked"]] == [1, 2]
    assert "lands at 00:35, late check-in needed" in out["ranked"][1]["flags"]
    assert f"is ₹{gap:,} cheaper but lands at 00:35 and needs a late check-in" \
        in out["explanation"]
    assert "rating" not in out["runner_up_wins_if"]
    cheap = compare.compare(db, trip_id=trip_id, quote_ids=ids, priority="cheapest", now=now)
    assert cheap["best"]["quote_id"] == ij["quote_id"]
    assert "lands at 00:35 and needs a late check-in" in cheap["explanation"].split(". ")[0]
