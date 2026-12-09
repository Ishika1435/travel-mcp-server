"""Dependencies between a trip's items (D4, D26).

relink() recomputes depends_on for every active item after each write, so the tree is
right whatever order things were booked in:
  flight   -> root (so are train, bus and cab: D58)
  stay     -> latest flight arriving in its city on the check-in day or the day before, or
              after midnight up to 06:00 the morning after (a late arrival still needs
              that night's room)
  activity -> the stay in its city covering its start, else a flight arriving that city
              earlier the same day
descendants() walks the tree with a recursive CTE, for previews now and repair in S5.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from sqlalchemy import literal, select
from sqlalchemy.orm import Session, aliased

from receipts.config import IST
from receipts.models import TripItem

ACTIVE = ("booked", "disrupted", "repaired", "unrepaired")
# D58: everything that carries travellers from one city to another. Trains and buses arrive
# like flights, so a stay or activity can depend on them; cabs are roots that nothing hangs
# on (a local ride has no arrival).
MOVES = ("flight", "train", "bus", "cab")
ARRIVALS = ("flight", "train", "bus")


def _day(dt):
    return dt.astimezone(IST).date()


LATE_ARRIVAL_BY = time(6, 0)  # IST: landing up to this time still needs the night before


def lands_after_midnight(lands_at: datetime) -> bool:
    """The one late-arrival rule (D43, D44, D46): landing from 00:00 up to and including
    06:00 IST. Repairs use it to keep the check-in night; compare_options uses it to flag a
    late check-in."""
    return lands_at.astimezone(IST).time() <= LATE_ARRIVAL_BY


def is_late_arrival(lands_at: datetime, check_in_at: datetime) -> bool:
    """Lands after midnight, by 06:00, the morning after the check-in day."""
    return (_day(lands_at) == _day(check_in_at) + timedelta(days=1)
            and lands_after_midnight(lands_at))


def lands_for_stay(lands_at: datetime, check_in_at: datetime) -> bool:
    """Whether a flight landing then gets the traveller to the stay's first night."""
    ci = _day(check_in_at)
    return (_day(lands_at) in (ci, ci - timedelta(days=1))
            or is_late_arrival(lands_at, check_in_at))


def first_night(lands_at: datetime) -> date:
    """The first night someone landing then needs a room for: landing by 06:00 needs the
    night before."""
    if lands_after_midnight(lands_at):
        return _day(lands_at) - timedelta(days=1)
    return _day(lands_at)


def _parent(item: TripItem, items: list[TripItem]) -> str | None:
    if item.kind in MOVES:
        return None
    flights = [f for f in items if f.kind in ARRIVALS and f.city_code == item.city_code]
    if item.kind == "stay":
        ok = [f for f in flights if lands_for_stay(f.ends_at, item.starts_at)]
        return max(ok, key=lambda f: (f.ends_at, f.id)).id if ok else None
    # activity
    stays = [s for s in items if s.kind == "stay" and s.city_code == item.city_code
             and s.starts_at <= item.starts_at < s.ends_at]
    if stays:
        return max(stays, key=lambda s: (s.starts_at, s.id)).id
    same_day = [f for f in flights
                if _day(f.ends_at) == _day(item.starts_at) and f.ends_at <= item.starts_at]
    return max(same_day, key=lambda f: (f.ends_at, f.id)).id if same_day else None


def relink(session: Session, trip_id: str) -> None:
    items = session.scalars(
        select(TripItem).where(TripItem.trip_id == trip_id, TripItem.status.in_(ACTIVE))
        .execution_options(populate_existing=True)
    ).all()
    for item in items:
        parent = _parent(item, items)
        if item.depends_on != parent:
            item.depends_on = parent
    # Cancelled items keep no links in either direction.
    for item in session.scalars(select(TripItem).where(
            TripItem.trip_id == trip_id, TripItem.status == "cancelled",
            TripItem.depends_on.is_not(None))):
        item.depends_on = None
    session.flush()


def descendants(session: Session, item_id: str) -> list[TripItem]:
    """Every item that depends on item_id, directly or indirectly, parents before children."""
    tree = (
        select(TripItem.id, literal(1).label("depth"))
        .where(TripItem.depends_on == item_id)
        .cte("tree", recursive=True)
    )
    child = aliased(TripItem)
    tree = tree.union_all(
        select(child.id, (tree.c.depth + 1).label("depth"))
        .where(child.depends_on == tree.c.id)
    )
    rows = session.execute(select(tree.c.id, tree.c.depth)).all()
    depth = {r.id: r.depth for r in rows}
    if not depth:
        return []
    items = session.scalars(select(TripItem).where(TripItem.id.in_(depth))).all()
    return sorted(items, key=lambda i: (depth[i.id], i.starts_at, i.id))
