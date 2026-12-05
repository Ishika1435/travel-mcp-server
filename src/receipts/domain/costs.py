"""split_costs (D46): share a trip's net spend between people. Read-only; stores nothing.

The net is read from the ledger: charges minus refunds. Shares are split by weight with the
largest-remainder method, so they add up exactly to the net: everyone first gets the rounded-
down amount, then the units left over go one each to the largest remainders (ties to the
earlier name). The unit is a whole rupee when the amount is whole rupees, otherwise a paisa.
The trip total and each item are each split this way.
"""

from __future__ import annotations

import math
from fractions import Fraction
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from receipts.domain import trips
from receipts.domain.formatting import inr, rupees
from receipts.domain.ledger import totals
from receipts.errors import DomainError
from receipts.models import LedgerEntry, TripItem

MIN_PEOPLE, MAX_PEOPLE = 2, 9
MAX_NAME = 40
MAX_WEIGHT = 1000


def _people(people: Any) -> list[str]:
    if isinstance(people, bool):
        people = None
    if isinstance(people, int):
        if not MIN_PEOPLE <= people <= MAX_PEOPLE:
            raise DomainError(f"people must be from 2 to 9; got {people}.",
                              ["Give the number of people sharing, from 2 to 9",
                               "Or give their names as a list, e.g. ['Asha', 'Ravi']"])
        return [f"Person {i}" for i in range(1, people + 1)]
    if not isinstance(people, list) or not all(isinstance(p, str) for p in people):
        raise DomainError("people must be a number from 2 to 9, or a list of 2 to 9 short "
                          "names, e.g. ['Asha', 'Ravi'].",
                          ["Give the number of people sharing",
                           "Or give their names as a list of text"])
    names = [" ".join(p.split()) for p in people]
    if not MIN_PEOPLE <= len(names) <= MAX_PEOPLE:
        raise DomainError(f"people must list 2 to 9 names; got {len(names)}.",
                          ["Split between 2 to 9 people",
                           "For one person, the trip total is their share"])
    for n in names:
        if not n:
            raise DomainError("A name in people is empty.",
                              ["Give every person a short name",
                               "Or give just the number of people"])
        if len(n) > MAX_NAME:
            raise DomainError(f"The name '{n[:20]}...' is longer than {MAX_NAME} characters.",
                              ["Use a short name or initials",
                               "Or give just the number of people"])
    lower = [n.casefold() for n in names]
    dup = next((n for i, n in enumerate(names) if lower[i] in lower[:i]), None)
    if dup:
        raise DomainError(f"The name '{dup}' is listed twice.",
                          ["Give each person a different name, e.g. 'Asha K' and 'Asha R'",
                           "Or give just the number of people"])
    return names


def _weights(shares: Any, n: int) -> list[Fraction]:
    if shares is None:
        return [Fraction(1)] * n
    if not isinstance(shares, list) or len(shares) != n:
        raise DomainError(f"shares must be a list of {n} numbers, one per person, in the same "
                          "order as people.",
                          ["Give one weight per person, e.g. [2, 1, 1] for a double share",
                           "Leave shares out to split equally"])
    out = []
    for w in shares:
        ok = (isinstance(w, (int, float)) and not isinstance(w, bool)
              and math.isfinite(w) and 0 < w <= MAX_WEIGHT)
        if not ok:
            raise DomainError(f"Each share must be a number above 0 and up to {MAX_WEIGHT}; "
                              f"got {w!r}.",
                              ["Use weights such as [2, 1, 1]",
                               "Leave shares out to split equally"])
        out.append(Fraction(str(w)))
    return out


def allocate(total: int, weights: list[Fraction]) -> list[int]:
    """Split total (paise) by weight; the parts add up exactly to total."""
    unit = 100 if total % 100 == 0 else 1
    units = total // unit
    whole = sum(weights)
    exact = [Fraction(units) * w / whole for w in weights]
    base = [math.floor(e) for e in exact]
    left = units - sum(base)
    order = sorted(range(len(weights)), key=lambda i: (-(exact[i] - base[i]), i))
    for i in order[:left]:
        base[i] += 1
    return [b * unit for b in base]


def split(session: Session, *, trip_id: str, people: Any, shares: Any) -> dict[str, Any]:
    trip = trips.get(session, trip_id)
    names = _people(people)
    weights = _weights(shares, len(names))
    tot = totals(session, trip.id)

    rows = session.execute(
        select(LedgerEntry.booking_id,
               func.sum(case((LedgerEntry.entry_type == "charge", LedgerEntry.amount_paise),
                             else_=0)),
               func.sum(case((LedgerEntry.entry_type == "refund", LedgerEntry.amount_paise),
                             else_=0)),
               func.min(LedgerEntry.id))
        .where(LedgerEntry.trip_id == trip.id)
        .group_by(LedgerEntry.booking_id)
        .order_by(func.min(LedgerEntry.id))).all()
    labels = dict(session.execute(
        select(TripItem.booking_id, TripItem.label).where(TripItem.trip_id == trip.id)).all())

    items = []
    for booking_id, charged, refunded, _ in rows:
        net = int(charged) - int(refunded)
        parts = allocate(net, weights)
        items.append({
            "booking_id": booking_id,
            "what": labels.get(booking_id, "Other ledger entries"),
            "charged": inr(int(charged)),
            "refunded": inr(int(refunded)),
            "net": inr(net),
            "shares": {n: inr(p) for n, p in zip(names, parts)},
        })

    net = tot.net_paise
    parts = allocate(net, weights)
    whole = sum(weights)
    equal = shares is None
    return {
        "ok": True,
        "trip_id": trip.id,
        "net_spend": inr(net),
        "people": [{"name": n, "weight": f"{w.numerator}/{w.denominator}" if w.denominator != 1
                    else str(w.numerator), "fraction": f"{float(w / whole):.4f}",
                    "share": inr(p), "share_inr": rupees(p)}
                   for n, w, p in zip(names, weights, parts)],
        "items": items,
        "check": (f"The shares add up to {inr(sum(parts))}, the trip's net spend in the ledger: "
                  f"charges {inr(tot.charged_paise)} minus refunds {inr(tot.refunded_paise)}."),
        "rounding": ("Split " + ("equally" if equal else "by the weights given") + ", in whole "
                     "rupees (paise if the amount has paise); the rupees left over by rounding "
                     "go one each to the largest remainders, ties to the earlier name, so the "
                     "shares add up exactly. Each item is rounded on its own, so a person's "
                     "item shares can differ from their total share by a rupee or two."),
        "next_step": ("Tell the user each person's share and the check line. split_costs only "
                      "reads the ledger; nothing is paid, charged or stored, and names are not "
                      "kept."),
        "changed": "Nothing: split_costs only reads. Names are not stored.",
        "trip_total": inr(net),
        "remaining_budget": inr(tot.remaining_paise),
    }
