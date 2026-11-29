"""D8/D18: the seed is deterministic, covers the window, and ~5% of items are scarce."""

from __future__ import annotations

import os
import subprocess
import sys
from collections import Counter
from datetime import timedelta

import pytest

from receipts.config import IST, WINDOW_END, WINDOW_START
from receipts.seed import (
    ACTIVITIES, checksum, db_checksum, generate, seed_if_needed, summary,
)


@pytest.fixture(scope="module")
def rows():
    return generate()


def test_same_seed_same_data_in_process(rows):
    assert checksum(generate()) == checksum(rows)


def test_same_seed_same_data_across_processes(rows):
    """Hash randomisation must not leak into the data."""
    code = "from receipts.seed import generate, checksum; print(checksum(generate()))"
    env = {**os.environ, "PYTHONHASHSEED": "12345",
           "PYTHONPATH": os.pathsep.join(sys.path)}
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True,
                         text=True, check=True)
    assert out.stdout.strip() == checksum(rows)


def test_ids_unique_and_fit_columns(rows):
    assert len({r["id"] for r in rows}) == len(rows)
    assert max(len(r["id"]) for r in rows) <= 40
    assert max(len(r["title"]) for r in rows) <= 120
    assert max(len(r["product_code"]) for r in rows) <= 20


def test_kinds_and_sizes(rows):
    s = summary(rows)
    assert s["flight"] > 15000 and s["stay"] == 6000 and s["activity"] > 4000
    assert len({r["city_code"] for r in rows}) == 10


def test_about_five_percent_scarce(rows):
    share = summary(rows)["scarce"] / len(rows)
    assert 0.04 <= share <= 0.065, share


def test_window_covered(rows):
    days = {r["starts_at"].astimezone(IST).date() for r in rows}
    assert min(days) == WINDOW_START
    assert max(days) == WINDOW_END
    last_night = max(r["starts_at"] for r in rows if r["kind"] == "stay").date()
    assert last_night == WINDOW_END - timedelta(days=1)


def test_prices_positive_whole_rupees_and_ist(rows):
    for r in rows:
        assert r["price_paise"] > 0 and r["price_paise"] % 100 == 0
        assert r["starts_at"].utcoffset() == timedelta(hours=5, minutes=30)
        assert r["ends_at"] > r["starts_at"]
        assert r["capacity_left"] == r["capacity_total"] >= 1


def test_flights_have_origin(rows):
    assert all(r["origin_code"] for r in rows if r["kind"] == "flight")
    assert all(r["origin_code"] is None for r in rows if r["kind"] != "flight")


def test_closed_weekdays_respected(rows):
    for city, acts in ACTIVITIES.items():
        for n, (*_, closed) in enumerate(acts, start=1):
            if closed is None:
                continue
            code = f"{city}-A{n}"
            weekdays = Counter(r["starts_at"].weekday() for r in rows if r["product_code"] == code)
            assert closed not in weekdays


def test_peak_season_costs_more(rows):
    def avg(month_day):
        vals = [r["price_paise"] for r in rows
                if r["product_code"] == "GOI-H3" and r["starts_at"].strftime("%m-%d") == month_day]
        return sum(vals) / len(vals)
    assert avg("12-28") > avg("02-10")


# --- against Postgres -------------------------------------------------------


def test_database_matches_generated_data(db, rows):
    assert db_checksum(db) == checksum(rows)


def test_second_seed_is_skipped(db):
    assert seed_if_needed(db)["action"] == "skipped"
