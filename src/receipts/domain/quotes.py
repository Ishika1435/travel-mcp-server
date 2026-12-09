"""Quotes: a price held for 15 minutes for one search result (D7, D17)."""

from __future__ import annotations

import random
import secrets
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, exists, select
from sqlalchemy.orm import Session

from receipts.config import QUOTE_TTL_MINUTES
from receipts.domain.formatting import inr, ist
from receipts.domain.inventory import Offer
from receipts.errors import DomainError
from receipts.models import Booking, Inventory, Quote, QuoteLine

PURGE_PROBABILITY = 1 / 50


def new_quote_id() -> str:
    return "q_" + secrets.token_urlsafe(12)


def issue(session: Session, offers: list[Offer], params: dict[str, Any], now: datetime) -> list[Quote]:
    """Create one quote per offer, in the caller's transaction."""
    expires = now + timedelta(minutes=QUOTE_TTL_MINUTES)
    quotes = []
    for o in offers:
        q = Quote(
            id=new_quote_id(), kind=o.kind, product_code=o.product_code, units=o.units,
            price_paise=o.total_paise, params=params, expires_at=expires,
        )
        session.add(q)
        quotes.append(q)
    session.flush()
    session.add_all(
        QuoteLine(quote_id=q.id, inventory_id=l.inventory_id,
                  unit_price_paise=l.unit_price_paise, units=o.units)
        for q, o in zip(quotes, offers)
        for l in o.lines
    )
    session.flush()
    return quotes


def purge_expired(session: Session, now: datetime, *, probability: float = PURGE_PROBABILITY) -> int:
    """Occasionally delete unbooked quotes that expired more than a day ago."""
    if probability < 1 and random.random() >= probability:
        return 0
    cutoff = now - timedelta(days=1)
    result = session.execute(
        delete(Quote).where(
            Quote.expires_at < cutoff,
            ~exists().where(Booking.quote_id == Quote.id),
        )
    )
    return result.rowcount or 0


def current_price_paise(session: Session, quote: Quote) -> int:
    rows = session.execute(
        select(Inventory.price_paise, QuoteLine.units)
        .join(QuoteLine, QuoteLine.inventory_id == Inventory.id)
        .where(QuoteLine.quote_id == quote.id)
    ).all()
    return sum(p * u for p, u in rows)


def refresh(session: Session, old: Quote, now: datetime) -> Quote:
    """A fresh quote for exactly the same inventory rows and units at today's price (D53).
    The old quote stays expired; only the new one can be confirmed and booked."""
    lines = session.execute(
        select(QuoteLine.inventory_id, QuoteLine.units, Inventory.price_paise)
        .join(Inventory, Inventory.id == QuoteLine.inventory_id)
        .where(QuoteLine.quote_id == old.id).order_by(QuoteLine.inventory_id)).all()
    q = Quote(id=new_quote_id(), kind=old.kind, product_code=old.product_code,
              units=old.units, price_paise=sum(int(p) * int(u) for _, u, p in lines),
              params={**(old.params or {}), "refreshed_from": old.id},
              expires_at=now + timedelta(minutes=QUOTE_TTL_MINUTES))
    session.add(q)
    session.flush()
    session.add_all(QuoteLine(quote_id=q.id, inventory_id=i, unit_price_paise=int(p),
                              units=int(u)) for i, u, p in lines)
    session.flush()
    return q


def get_valid_quote(session: Session, quote_id: str, now: datetime) -> Quote:
    """Return the quote if it exists and hasn't expired; otherwise explain in plain words."""
    q = session.get(Quote, (quote_id or "").strip())
    if q is None:
        raise DomainError(
            f"I don't recognise the quote_id '{quote_id}'. Quote ids come from "
            "a search (search_flights, search_stays, search_activities, search_trains, "
            "search_buses or search_cabs) and look like q_ABC123...",
            ["Run the search again to get a fresh quote_id",
             "Check the quote_id was copied exactly"],
        )
    if q.expires_at < now:  # a quote holds up to and including its expiry time (B12)
        now_price = current_price_paise(session, q)
        change = (
            "The price hasn't changed."
            if now_price == q.price_paise
            else f"The price is now {inr(now_price)}."
        )
        raise DomainError(
            f"That quote expired at {ist(q.expires_at)}. It was {inr(q.price_paise)}. {change}",
            ["Call book_item(trip_id, quote_id) again WITHOUT a confirmation_id: it refreshes "
             "the quote and shows the current price and terms for a new yes",
             "Or run the same search again to get a fresh quote_id"],
        )
    return q
