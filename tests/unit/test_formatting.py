"""D2/D19: rupee formatting, city names and date rules, with plain-words errors."""

from __future__ import annotations

import pytest

from receipts.domain.cities import resolve_city, routes
from receipts.domain.formatting import inr, parse_day
from receipts.errors import DomainError


@pytest.mark.parametrize("paise,text", [
    (0, "₹0"), (99900, "₹999"), (100000, "₹1,000"), (1234567_00, "₹12,34,567"),
    (10_00_00_000_00, "₹10,00,00,000"), (150, "₹1.50"),
])
def test_inr_uses_indian_grouping(paise, text):
    assert inr(paise) == text


@pytest.mark.parametrize("raw,code", [
    ("Mumbai", "BOM"), ("bombay", "BOM"), ("BOM", "BOM"), ("  new delhi ", "DEL"),
    ("Bangalore", "BLR"), ("Cochin", "COK"), ("Mumbai, India", "BOM"), ("goa", "GOI"),
])
def test_city_aliases(raw, code):
    assert resolve_city(raw).code == code


def test_unknown_city_suggests_and_lists():
    with pytest.raises(DomainError) as e:
        resolve_city("Jaipurr")
    assert "Did you mean Jaipur?" in e.value.alternatives[0]
    assert "Did you mean Jaipur? (India, JAI)" in e.value.message


def test_unknown_city_without_close_match():
    assert resolve_city("Pune").code == "PNQ"  # D49: no longer outside the sample data
    with pytest.raises(DomainError) as e:
        resolve_city("Qwertyville")
    assert "Qwertyville" in e.value.message and len(e.value.alternatives) == 2
    assert "520 cities" in e.value.message or "cities in" in e.value.message


def test_empty_city():
    with pytest.raises(DomainError, match="missing"):
        resolve_city("  ", "origin city")


def test_routes_are_directed_and_unique():
    r = [(a.code, b.code) for a, b in routes()]
    assert len(r) == len(set(r)) == 54
    assert ("GOI", "DEL") in r and ("DEL", "GOI") in r
    assert ("GOI", "JAI") not in r


def test_parse_day_ok(now):
    assert str(parse_day("2026-12-18", "travel date", now)) == "2026-12-18"
    # D49: the window rolls: today, and dates after the legacy seed's March 2027, are fine.
    assert str(parse_day("2026-11-30", "travel date", now)) == "2026-11-30"
    assert str(parse_day("2027-06-01", "travel date", now)) == "2027-06-01"


@pytest.mark.parametrize("raw,needle", [
    ("18/12/2026", "YYYY-MM-DD"),
    ("tomorrow", "YYYY-MM-DD"),
    ("2026-11-02", "in the past"),
    ("2027-12-01", "outside the sample data"),  # D49: past today + 365 days
    ("2028-06-01", "outside the sample data"),
])
def test_parse_day_errors(now, raw, needle):
    with pytest.raises(DomainError) as e:
        parse_day(raw, "travel date", now)
    assert needle in e.value.message
    assert len(e.value.alternatives) == 2
    assert "Traceback" not in e.value.message
