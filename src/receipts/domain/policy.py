"""Refund policy for sample data (D25)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from receipts.domain.formatting import inr

POLICY_TEXT = ("Sample-data refund policy: full refund if cancelled at least 48 hours before it "
               "starts, 50% within 48 hours, nothing once it has started.")


@dataclass(frozen=True)
class Refund:
    paise: int
    percent: int
    reason: str


def refund_for(total_paise: int, starts_at: datetime, now: datetime) -> Refund:
    if now >= starts_at:
        return Refund(0, 0, "It has already started, so there is no refund.")
    hours = (starts_at - now) / timedelta(hours=1)
    if hours >= 48:
        return Refund(total_paise, 100, f"It starts in {int(hours)} hours, so the refund is full: "
                                         f"{inr(total_paise)}.")
    half = (total_paise // 2) // 100 * 100  # round down to whole rupees
    return Refund(half, 50, f"It starts in {int(hours)} hours (under 48), so the refund is 50%: "
                            f"{inr(half)}.")
