"""Rupees and IST formatting, and date input rules (D2, D19)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, tzinfo
from functools import lru_cache
from zoneinfo import ZoneInfo

from receipts.config import HORIZON_DAYS, IST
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


@lru_cache(maxsize=None)
def _zone(tz: str) -> ZoneInfo:
    return ZoneInfo(tz)


def zone_abbr(dt: datetime) -> str:
    """'IST', 'GMT', 'CET', or 'UTC+4' where the zone has no common abbreviation."""
    name = dt.tzname() or ""
    if name and name[0] in "+-":
        sign, rest = name[0], name[1:]
        hours, minutes = rest[:2].lstrip("0") or "0", rest[2:4]
        return f"UTC{sign}{hours}" + (f":{minutes}" if minutes and minutes != "00" else "")
    return name


def local(dt: datetime, tz: str = "Asia/Kolkata") -> str:
    """'05 Dec 2026, 06:40 IST' in Indian cities; '16 Mar 2027, 09:40 GMT' in London (D49)."""
    d = dt.astimezone(_zone(tz))
    return d.strftime("%d %b %Y, %H:%M ") + zone_abbr(d)


def local_time(dt: datetime, tz: str = "Asia/Kolkata") -> str:
    """'14:00 IST', '15:00 CET'."""
    d = dt.astimezone(_zone(tz))
    return d.strftime("%H:%M ") + zone_abbr(d)


def item_times(starts: datetime, ends: datetime, kind: str, city_code: str | None,
               origin_code: str | None = None) -> tuple[str, str]:
    """Start and end of a booked item in local time (D49): a flight departs in its origin's
    zone and lands in its destination's; stays and activities use their city's. Indian
    cities read exactly as before ('... IST')."""
    from receipts.domain.cities import BY_CODE

    def tz(code: str | None) -> str:
        c = BY_CODE.get(code or "")
        return c.tz if c else "Asia/Kolkata"

    start_tz = tz(origin_code) if origin_code else tz(city_code)  # D58: trains, buses, cabs
    return local(starts, start_tz), local(ends, tz(city_code))


def local_day(dt: datetime, tz: str = "Asia/Kolkata") -> date:
    return dt.astimezone(_zone(tz)).date()


def horizon_end(now: datetime) -> date:
    """The last bookable date: HORIZON_DAYS after today (IST)."""
    return now.astimezone(IST).date() + timedelta(days=HORIZON_DAYS)


def day_label(d: date) -> str:
    return d.strftime("%a %d %b %Y")


def window_text(now: datetime | None = None) -> str:
    if now is None:
        return f"today up to {HORIZON_DAYS} days ahead"
    today = now.astimezone(IST).date()
    return f"{today:%d %b %Y} to {horizon_end(now):%d %b %Y}"


def parse_day(raw: str, what: str, now: datetime, *, allow_window_end_plus_one: bool = False) -> date:
    """Parse YYYY-MM-DD and check it against today (IST) and the sample-data window."""
    text = (raw or "").strip()
    try:
        d = date.fromisoformat(text[:10]) if len(text) >= 10 else date.fromisoformat(text)
    except ValueError:
        raise DomainError(
            f"I couldn't read the {what} '{raw}'. Use the format YYYY-MM-DD, for example 2026-12-18.",
            ["Convert the date the user gave to YYYY-MM-DD and call again",
             f"Sample data covers {window_text(now)}"],
        ) from None
    today = now.astimezone(IST).date()
    if d < today:
        raise DomainError(
            f"The {what} {d:%d %b %Y} is in the past. Today is {today:%d %b %Y} (IST).",
            ["Ask the user for a future date", f"Sample data covers {window_text(now)}"],
        )
    end = horizon_end(now)
    last = end + timedelta(days=1) if allow_window_end_plus_one else end
    if d > last:
        raise DomainError(
            f"The {what} {d:%d %b %Y} is outside the sample data, which covers {window_text(now)}.",
            ["Pick a date in that range", "Tell the user this is a demo with sample data only"],
        )
    return d


def day_bounds(d: date, tz: str | tzinfo = IST) -> tuple[datetime, datetime]:
    """Midnight to midnight of `d` in a city's zone (IST by default). DST-safe."""
    z = _zone(tz) if isinstance(tz, str) else tz
    start = datetime(d.year, d.month, d.day, tzinfo=z)
    nxt = d + timedelta(days=1)
    return start, datetime(nxt.year, nxt.month, nxt.day, tzinfo=z)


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
