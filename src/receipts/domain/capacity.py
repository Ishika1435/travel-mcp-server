"""Capacity changes that can never oversell (D9, D24).

apply() takes the net change per inventory row (positive = take, negative = release) and
runs one conditional UPDATE per row in id order, so two writers never deadlock and a row
never goes below 0 or above its total. A failed take raises SoldOut; the caller's
savepoint then undoes any rows already changed.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable

from sqlalchemy import update
from sqlalchemy.orm import Session

from receipts.models import Inventory


class SoldOut(Exception):
    def __init__(self, inventory_id: str, units: int):
        super().__init__(inventory_id)
        self.inventory_id = inventory_id
        self.units = units


def net(take: Iterable[tuple[str, int]] = (), release: Iterable[tuple[str, int]] = ()) -> dict[str, int]:
    out: dict[str, int] = defaultdict(int)
    for inv, units in take:
        out[inv] += units
    for inv, units in release:
        out[inv] -= units
    return {k: v for k, v in out.items() if v != 0}


def apply(session: Session, deltas: dict[str, int]) -> None:
    for inv_id in sorted(deltas):
        d = deltas[inv_id]
        left = session.execute(
            update(Inventory.__table__)
            .where(Inventory.id == inv_id,
                   Inventory.capacity_left - d >= 0,
                   Inventory.capacity_left - d <= Inventory.capacity_total)
            .values(capacity_left=Inventory.capacity_left - d)
            .returning(Inventory.capacity_left)
        ).scalar()
        if left is None:
            if d > 0:
                raise SoldOut(inv_id, d)
            raise RuntimeError(f"releasing {-d} unit(s) of {inv_id} would exceed its capacity")
