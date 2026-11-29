"""Ledger totals: the ledger, not the bookings table, is the source of truth for money."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from receipts.domain.formatting import inr
from receipts.models import LedgerEntry, Trip


@dataclass(frozen=True)
class Totals:
    budget_paise: int
    charged_paise: int
    refunded_paise: int

    @property
    def net_paise(self) -> int:
        return self.charged_paise - self.refunded_paise

    @property
    def remaining_paise(self) -> int:
        return self.budget_paise - self.net_paise

    @property
    def over_budget(self) -> bool:
        return self.remaining_paise < 0

    def as_payload(self) -> dict[str, Any]:
        return {
            "budget_paise": self.budget_paise,
            "charged_paise": self.charged_paise,
            "refunded_paise": self.refunded_paise,
            "net_paise": self.net_paise,
            "remaining_paise": self.remaining_paise,
            "over_budget": self.over_budget,
        }

    def display(self) -> dict[str, Any]:
        return {
            "budget": inr(self.budget_paise),
            "spent": inr(self.charged_paise),
            "refunded": inr(self.refunded_paise),
            "trip_total": inr(self.net_paise),
            "remaining_budget": inr(self.remaining_paise),
            "over_budget": self.over_budget,
        }

    def warning(self) -> str | None:
        if not self.over_budget:
            return None
        return (f"This trip is now {inr(-self.remaining_paise)} over its {inr(self.budget_paise)} "
                "budget. Tell the user, and offer a cheaper option or a cancellation.")


def totals(session: Session, trip_id: str) -> Totals:
    budget = session.scalar(select(Trip.budget_paise).where(Trip.id == trip_id))
    charged, refunded = session.execute(
        select(
            func.coalesce(func.sum(case((LedgerEntry.entry_type == "charge",
                                         LedgerEntry.amount_paise), else_=0)), 0),
            func.coalesce(func.sum(case((LedgerEntry.entry_type == "refund",
                                         LedgerEntry.amount_paise), else_=0)), 0),
        ).where(LedgerEntry.trip_id == trip_id)
    ).one()
    return Totals(int(budget), int(charged), int(refunded))
