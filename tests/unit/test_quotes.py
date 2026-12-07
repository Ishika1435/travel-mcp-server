"""D17: quotes hold a price for 15 minutes, then fail with the current price."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select, update

from receipts.domain import quotes, search
from receipts.errors import DomainError
from receipts.models import Inventory, Quote, QuoteLine


def _one_quote(db, now):
    out = search.search_flights(
        db, origin="BOM", destination="BLR", date="2027-01-12", passengers=1,
        max_price_rupees=None, sort_by="price", limit=1, now=now,
    )
    return out["results"][0]


def test_valid_until_expiry(db, now):
    r = _one_quote(db, now)
    q = quotes.get_valid_quote(db, r["quote_id"], now + timedelta(minutes=14, seconds=59))
    assert q.price_paise == r["quoted_price_inr"] * 100


def test_expired_quote_same_price(db, now):
    r = _one_quote(db, now)
    # B12: a quote holds up to and including its expiry time, and not a second longer.
    quotes.get_valid_quote(db, r["quote_id"], now + timedelta(minutes=15))
    with pytest.raises(DomainError) as e:
        quotes.get_valid_quote(db, r["quote_id"], now + timedelta(minutes=15, seconds=1))
    assert "expired at 30 Nov 2026, 10:15 IST" in e.value.message
    assert "hasn't changed" in e.value.message
    assert "WITHOUT a confirmation_id" in e.value.alternatives[0]  # D53: refresh in step 1
    assert "search again" in e.value.alternatives[1]


def test_expired_quote_reports_new_price(db, now):
    r = _one_quote(db, now)
    line = db.scalar(select(QuoteLine).where(QuoteLine.quote_id == r["quote_id"]))
    db.execute(update(Inventory).where(Inventory.id == line.inventory_id)
               .values(price_paise=Inventory.price_paise + 50000))
    with pytest.raises(DomainError) as e:
        quotes.get_valid_quote(db, r["quote_id"], now + timedelta(hours=1))
    from receipts.domain.formatting import inr

    assert f"It was {inr(r['quoted_price_inr'] * 100)}." in e.value.message
    assert f"The price is now {inr((r['quoted_price_inr'] + 500) * 100)}." in e.value.message


def test_unknown_quote(db, now):
    with pytest.raises(DomainError, match="don't recognise"):
        quotes.get_valid_quote(db, "q_nope", now)


def test_purge_removes_only_old_unbooked(db, now):
    r = _one_quote(db, now)
    removed = quotes.purge_expired(db, now + timedelta(days=2), probability=1)
    assert removed >= 1
    assert db.get(Quote, r["quote_id"]) is None
    fresh = _one_quote(db, now + timedelta(days=2))
    quotes.purge_expired(db, now + timedelta(days=2), probability=1)
    assert db.get(Quote, fresh["quote_id"]) is not None
