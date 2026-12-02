"""Rupees and IST formatting, and date input rules (D2, D19)."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from receipts.config import IST, WINDOW_END, WINDOW_START
from receipts.errors import DomainError


def inr(paise: int) -> str:
    """Format paise as rupees with Indian digit grouping: 123456700 -> '₹12,34,567'."""
    rupees, rem = divmod(abs(int(paise)), 100)
    s = str(rupees)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        s = ",".join(groups) + "," + tail
    out = f"₹{s}" + (f".{rem:02d}" if rem else "")
    return ("-" if paise < 0 else "") + out


def rupees(paise: int) -> int | float:
    r, rem = divmod(int(paise), 100)
    return r if rem == 0 else int(paise) / 100


def redact_trip_id(trip_id: str) -> str:
    """'trp_iz_s…kQkg': enough to tell trips apart, never enough to open one (A1).
    Trip ids are the only key to a trip, so receipts and their public page show this."""
    return f"{trip_id[:8]}…{trip_id[-4:]}" if len(trip_id) > 12 else "trp_…"


def ist(dt: datetime) -> str:
    """'05 Dec 2026, 06:40 IST'"""
    return dt.astimezone(IST).strftime("%d %b %Y, %H:%M IST")


def ist_time(dt: datetime) -> str:
    return dt.astimezone(IST).strftime("%H:%M")


def day_label(d: date) -> str:
    return d.strftime("%a %d %b %Y")


def window_text() -> str:
    return f"{WINDOW_START:%d %b %Y} to {WINDOW_END:%d %b %Y}"


def parse_day(raw: str, what: str, now: datetime, *, allow_window_end_plus_one: bool = False) -> date:
    """Parse YYYY-MM-DD and check it against today (IST) and the sample-data window."""
    text = (raw or "").strip()
    try:
        d = date.fromisoformat(text[:10]) if len(text) >= 10 else date.fromisoformat(text)
    except ValueError:
        raise DomainError(
            f"I couldn't read the {what} '{raw}'. Use the format YYYY-MM-DD, for example 2026-12-18.",
            ["Convert the date the user gave to YYYY-MM-DD and call again",
             f"Sample data covers {window_text()}"],
        ) from None
    today = now.astimezone(IST).date()
    if d < today:
        raise DomainError(
            f"The {what} {d:%d %b %Y} is in the past. Today is {today:%d %b %Y} (IST).",
            ["Ask the user for a future date", f"Sample data covers {window_text()}"],
        )
    last = WINDOW_END + timedelta(days=1) if allow_window_end_plus_one else WINDOW_END
    if d < WINDOW_START or d > last:
        raise DomainError(
            f"The {what} {d:%d %b %Y} is outside the sample data, which covers {window_text()}.",
            ["Pick a date in that range", "Tell the user this is a demo with sample data only"],
        )
    return d


def day_bounds(d: date) -> tuple[datetime, datetime]:
    start = datetime(d.year, d.month, d.day, tzinfo=IST)
    return start, start + timedelta(days=1)


def check_count(value: int, what: str, low: int, high: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < low or value > high:
        raise DomainError(
            f"The number of {what} must be a whole number from {low} to {high}; got {value!r}.",
            [f"Use a {what} count between {low} and {high}",
             "Split a larger group into separate searches"],
        )
    return value


def check_limit(limit: int) -> int:
    return check_count(limit, "results", 1, 20)


def check_price(max_price_rupees: int | float | None, what: str = "max price") -> int | None:
    if max_price_rupees is None:
        return None
    try:
        value = float(max_price_rupees)
    except (TypeError, ValueError):
        value = -1
    if value <= 0:
        raise DomainError(
            f"The {what} must be a positive amount in rupees; got {max_price_rupees!r}.",
            ["Leave it out to see all prices", "Give a number such as 8000"],
        )
    return int(round(value * 100))


def check_choice(value: str, what: str, choices: tuple[str, ...]) -> str:
    v = (value or "").strip().lower()
    if v not in choices:
        raise DomainError(
            f"{what} must be one of: {', '.join(choices)}; got '{value}'.",
            [f"Use {what}='{choices[0]}'", "Leave it out to use the default"],
        )
    return v
