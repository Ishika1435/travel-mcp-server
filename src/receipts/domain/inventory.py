"""Inventory provider interface (D8) and the Postgres-backed synthetic provider.

A real airline or hotel API would implement the same Protocol. Providers only find
offers; quoting, formatting and error wording live in receipts.domain.search.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.orm import Session

from receipts.domain import generate, routes
from receipts.domain.cities import BY_CODE
from receipts.domain.formatting import day_bounds
from receipts.models import Inventory


def _tz(code: str) -> str:
    c = BY_CODE.get(code)
    return c.tz if c else "Asia/Kolkata"


@dataclass(frozen=True)
class Line:
    inventory_id: str
    unit_price_paise: int


@dataclass
class Offer:
    kind: str
    product_code: str
    title: str
    city_code: str
    starts_at: datetime
    ends_at: datetime
    units: int
    lines: list[Line]
    capacity_left: int
    origin_code: str | None = None
    rating: Decimal | None = None
    attrs: dict[str, Any] = field(default_factory=dict)

    @property
    def unit_total_paise(self) -> int:
        """Price for one unit (one passenger, one room for all nights, one participant)."""
        return sum(l.unit_price_paise for l in self.lines)

    @property
    def total_paise(self) -> int:
        return self.unit_total_paise * self.units


class InventoryProvider(Protocol):
    def flights(self, origin: str, destination: str, day: date, passengers: int,
                after: datetime, max_price_paise: int | None) -> list[Offer]: ...

    def stays(self, city: str, check_in: date, check_out: date, rooms: int,
              max_nightly_paise: int | None, min_rating: float | None,
              held_by_trip: str | None = None) -> list[Offer]: ...

    def activities(self, city: str, day: date, participants: int, after: datetime,
                   category: str | None, max_price_paise: int | None) -> list[Offer]: ...

    def flight_days_with_seats(self, origin: str, destination: str, days: list[date],
                               passengers: int, after: datetime) -> dict[date, int]: ...

    def has_route(self, origin: str, destination: str) -> bool: ...


class SyntheticProvider:
    """Searches the `inventory` table: the legacy seed plus rows generated on demand.
    Every method first makes sure the scopes it reads exist (generate.ensure_*, D49), and
    reads days in the city's own time zone (the origin's, for flights)."""

    def __init__(self, session: Session):
        self.s = session

    def flights(self, origin, destination, day, passengers, after, max_price_paise):
        generate.ensure_flights(self.s, origin, destination, [day])
        lo, hi = day_bounds(day, _tz(origin))
        q = select(Inventory).where(
            Inventory.kind == "flight",
            Inventory.origin_code == origin,
            Inventory.city_code == destination,
            Inventory.starts_at >= lo,
            Inventory.starts_at < hi,
            Inventory.starts_at > after,
            Inventory.capacity_left >= passengers,
        )
        if max_price_paise is not None:
            q = q.where(Inventory.price_paise <= max_price_paise)
        return [
            Offer(
                kind="flight", product_code=r.product_code, title=r.title,
                city_code=r.city_code, origin_code=r.origin_code,
                starts_at=r.starts_at, ends_at=r.ends_at, units=passengers,
                lines=[Line(r.id, r.price_paise)], capacity_left=r.capacity_left,
                attrs=r.attrs,
            )
            for r in self.s.scalars(q.order_by(Inventory.starts_at))
        ]

    def stays(self, city, check_in, check_out, rooms, max_nightly_paise, min_rating,
              held_by_trip=None):
        """held_by_trip: count rooms that trip's own active bookings hold as free, for
        moving its stay to overlapping dates (D53). The change itself nets the release
        against the take in one transaction (capacity.net), so this can never oversell."""
        nights = (check_out - check_in).days
        generate.ensure_stays(self.s, city, [check_in + timedelta(days=i) for i in range(nights)])
        tz = _tz(city)
        lo, hi = day_bounds(check_in, tz)[0], day_bounds(check_out, tz)[0]
        left: Any = Inventory.capacity_left
        if held_by_trip:
            from receipts.models import Booking, BookingLine

            held = (select(func.coalesce(func.sum(BookingLine.units), 0))
                    .join(Booking, Booking.id == BookingLine.booking_id)
                    .where(BookingLine.inventory_id == Inventory.id,
                           Booking.trip_id == held_by_trip,
                           Booking.status.in_(("confirmed", "disrupted")))
                    .correlate(Inventory).scalar_subquery())
            left = Inventory.capacity_left + held
        q = (
            select(
                Inventory.product_code,
                func.min(Inventory.title).label("title"),
                func.min(Inventory.rating).label("rating"),
                func.min(left).label("left"),
                func.sum(Inventory.price_paise).label("total"),
                func.array_agg(aggregate_order_by(Inventory.id, Inventory.starts_at)).label("ids"),
                func.array_agg(
                    aggregate_order_by(Inventory.price_paise, Inventory.starts_at)
                ).label("prices"),
            )
            .where(
                Inventory.kind == "stay",
                ~Inventory.product_code.like("GS-%"),  # D54: v1 generated stays are kept
                                                       # for receipts, no longer offered
                Inventory.city_code == city,
                Inventory.starts_at >= lo,
                Inventory.starts_at < hi,
            )
            .group_by(Inventory.product_code)
            .having(func.count() == nights, func.min(left) >= rooms)
        )
        if min_rating is not None:
            q = q.having(func.min(Inventory.rating) >= min_rating)
        if max_nightly_paise is not None:
            q = q.having(func.sum(Inventory.price_paise) <= max_nightly_paise * nights)
        groups = self.s.execute(q).all()
        if not groups:
            return []
        first_ids = [g.ids[0] for g in groups]
        attrs = dict(self.s.execute(
            select(Inventory.id, Inventory.attrs).where(Inventory.id.in_(first_ids))
        ).all())
        start, _ = day_bounds(check_in, tz)
        end, _ = day_bounds(check_out, tz)
        return [
            Offer(
                kind="stay", product_code=g.product_code, title=g.title, city_code=city,
                starts_at=start.replace(hour=14), ends_at=end.replace(hour=11),
                units=rooms,
                lines=[Line(i, p) for i, p in zip(g.ids, g.prices)],
                capacity_left=g.left, rating=g.rating, attrs=attrs[g.ids[0]],
            )
            for g in groups
        ]

    def activities(self, city, day, participants, after, category, max_price_paise):
        generate.ensure_activities(self.s, city, [day])
        lo, hi = day_bounds(day, _tz(city))
        q = select(Inventory).where(
            Inventory.kind == "activity",
            ~Inventory.product_code.like("GA-%"),  # D54: v1 generated tours: kept, not offered
            Inventory.city_code == city,
            Inventory.starts_at >= lo,
            Inventory.starts_at < hi,
            Inventory.starts_at > after,
            Inventory.capacity_left >= participants,
        )
        if category:
            q = q.where(Inventory.attrs["category"].astext == category)
        else:  # transfers only when asked for (search_transfers, or category='transfer')
            q = q.where(or_(Inventory.attrs["category"].astext.is_(None),
                            Inventory.attrs["category"].astext != "transfer"))
        if max_price_paise is not None:
            q = q.where(Inventory.price_paise <= max_price_paise)
        return [
            Offer(
                kind="activity", product_code=r.product_code, title=r.title,
                city_code=r.city_code, starts_at=r.starts_at, ends_at=r.ends_at,
                units=participants, lines=[Line(r.id, r.price_paise)],
                capacity_left=r.capacity_left, rating=r.rating, attrs=r.attrs,
            )
            for r in self.s.scalars(q.order_by(Inventory.starts_at))
        ]

    def ground(self, kind: str, origin: str | None, destination: str, day: date,
               after: datetime, min_left: int = 1) -> list[Offer]:
        """Trains, buses and cabs (D58) from origin to destination on `day` (origin's local
        day); origin=None: local cabs within `destination`. One unit each: the search sizes
        units (per traveller, or per car)."""
        from receipts.domain import ground

        if origin:
            ground.ensure_route(self.s, kind, origin, destination, [day])
        else:
            ground.ensure_local(self.s, destination, [day])
        lo, hi = day_bounds(day, _tz(origin or destination))
        q = select(Inventory).where(
            Inventory.kind == kind,
            Inventory.city_code == destination,
            (Inventory.origin_code == origin) if origin else Inventory.origin_code.is_(None),
            Inventory.starts_at >= lo,
            Inventory.starts_at < hi,
            Inventory.starts_at > after,
            Inventory.capacity_left >= min_left,
        )
        return [
            Offer(
                kind=kind, product_code=r.product_code, title=r.title,
                city_code=r.city_code, origin_code=r.origin_code,
                starts_at=r.starts_at, ends_at=r.ends_at, units=1,
                lines=[Line(r.id, r.price_paise)], capacity_left=r.capacity_left,
                attrs=r.attrs,
            )
            for r in self.s.scalars(q.order_by(Inventory.starts_at, Inventory.id))
        ]

    def flight_days_with_seats(self, origin, destination, days, passengers, after):
        if not days:
            return {}
        generate.ensure_flights(self.s, origin, destination, list(days))
        tz = _tz(origin)
        lo, hi = day_bounds(min(days), tz)[0], day_bounds(max(days), tz)[1]
        local_day = func.date(func.timezone(tz, Inventory.starts_at))
        rows = self.s.execute(
            select(local_day, func.count())
            .where(
                Inventory.kind == "flight",
                Inventory.origin_code == origin,
                Inventory.city_code == destination,
                Inventory.starts_at >= lo,
                Inventory.starts_at < hi,
                Inventory.starts_at > after,
                Inventory.capacity_left >= passengers,
            )
            .group_by(local_day)
        ).all()
        wanted = set(days)
        return {d: n for d, n in rows if d in wanted}

    def has_route(self, origin, destination):
        return routes.has_route(origin, destination)  # in memory, no query (D49)
