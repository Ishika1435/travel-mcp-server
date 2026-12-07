"""Refund policy for sample data (D25) and the cancellation terms shown before booking (D40)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from receipts.domain.formatting import inr, ist, local

POLICY_TEXT = ("Sample-data refund policy: full refund if cancelled at least 48 hours before it "
               "starts, 50% within 48 hours, nothing once it has started.")

REGRET_WINDOW = timedelta(minutes=60)  # D40
REGRET_MAX_PER_TRIP = 3
REGRET_TEXT = ("Regret window: a full refund if cancelled within 60 minutes of booking with "
               "book_item, as long as it hasn't started, even inside 48 hours. Once per item per "
               "trip, at most 3 times per trip, and not for bookings made by change_booking.")
FREE_BAND = timedelta(hours=48)


@dataclass(frozen=True)
class Refund:
    paise: int
    percent: int
    reason: str


def starts_in(hours: float) -> str:
    """'about 102 days' when more than 72 hours away, else whole hours: never
    'starts in 2450 hours'."""
    if hours > 72:
        return f"about {round(hours / 24)} days"
    if hours < 1:
        return "less than an hour"
    h = int(hours)
    return f"{h} hour{'s' if h != 1 else ''}"


def ago(minutes: int) -> str:
    if minutes < 1:
        return "just now"
    return f"{minutes} minute{'s' if minutes != 1 else ''} ago"


def refund_for(total_paise: int, starts_at: datetime, now: datetime) -> Refund:
    if now >= starts_at:
        return Refund(0, 0, "It has already started, so there is no refund.")
    hours = (starts_at - now) / timedelta(hours=1)
    if hours >= 48:
        return Refund(total_paise, 100, f"It starts in {starts_in(hours)}, so the refund is "
                                         f"full: {inr(total_paise)}.")
    half = (total_paise // 2) // 100 * 100  # round down to whole rupees
    return Refund(half, 50, f"It starts in {starts_in(hours)} (under 48 hours), so the refund "
                            f"is 50%: {inr(half)}.")


def regret_refund(total_paise: int, booked_at: datetime, now: datetime) -> Refund:
    minutes = max(0, int((now - booked_at) / timedelta(minutes=1)))
    return Refund(total_paise, 100,
                  f"Booked {ago(minutes)}, within the 60-minute regret window, so the "
                  f"refund is full: {inr(total_paise)}.")


def free_until(starts_at: datetime, now: datetime, regret_until: datetime | None) -> datetime | None:
    """The last moment a cancellation is refunded in full, or None if that has passed.
    Inclusive (B12): cancelling at exactly this time still gets the full refund. Nothing is
    refunded once the item has started."""
    if now >= starts_at:
        return None
    best = starts_at - FREE_BAND
    if regret_until is not None:
        best = max(best, min(regret_until, starts_at))
    return best if best >= now else None


def _refund_now(refund: Refund) -> str:
    return f"{inr(refund.paise)} ({refund.percent}%)"


def compact_terms(total_paise: int, starts_at: datetime, now: datetime,
                  tz: str = "Asia/Kolkata") -> dict[str, Any]:
    """For a search result, assuming it is booked now and the regret window applies.
    D56: the deadline is shown in the item's local time (where it starts); IST in India."""
    until = now + REGRET_WINDOW
    refund = (regret_refund(total_paise, now, now) if now < starts_at
              else refund_for(total_paise, starts_at, now))
    fu = free_until(starts_at, now, until)
    return {
        "free_cancellation_until": local(fu, tz) if fu else None,
        "refund_if_cancelled_now": _refund_now(refund),
    }


def full_terms(total_paise: int, starts_at: datetime, now: datetime, *,
               regret_until: datetime | None, regret_note: str, refund: Refund,
               basis_text: str, tz: str = "Asia/Kolkata") -> dict[str, Any]:
    """The full block for the confirmation step, the book reply and receipt, and the summary.
    D56: times are local to where the item starts (IST in India)."""
    fu = free_until(starts_at, now, regret_until)
    if now >= starts_at:
        after = "It has started, so cancelling refunds nothing."
    elif fu is None:
        after = (f"No free cancellation is left: 50% back until it starts at "
                 f"{local(starts_at, tz)}, nothing once it has started.")
    elif fu >= starts_at:
        after = (f"It starts at {local(starts_at, tz)}; once it has started, cancelling "
                 "refunds nothing.")
    else:
        after = (f"After {local(fu, tz)}: 50% back until it starts at {local(starts_at, tz)}, "
                 "nothing once it has started.")
    return {
        "free_cancellation_until": local(fu, tz) if fu else None,
        "refund_if_cancelled_now": _refund_now(refund),
        "basis": basis_text,
        "regret_window": regret_note,
        "after_that": after,
        "starts_within_48_hours": bool(now < starts_at and starts_at - now < FREE_BAND),
        "policy": f"{POLICY_TEXT} {REGRET_TEXT}",
    }
