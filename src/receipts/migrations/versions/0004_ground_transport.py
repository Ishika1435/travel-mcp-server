"""Ground transport kinds: train, bus and cab (D58).

Widens the kind CHECK on inventory, quotes, bookings and trip_items. Only adds allowed
values: no row, receipt or money column changes, so every existing receipt still verifies.
Ground inventory is generated on demand into the existing inventory table (D49), so no new
table is needed.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-09
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

TABLES = ("inventory", "quotes", "bookings", "trip_items")
OLD = "kind IN ('flight','stay','activity')"
NEW = "kind IN ('flight','stay','activity','train','bus','cab')"


def _swap(condition: str) -> None:
    for table in TABLES:
        name = op.f(f"ck_{table}_kind")
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(name, table, condition)


def upgrade() -> None:
    _swap(NEW)


def downgrade() -> None:
    # Fails while any train, bus or cab row exists, by design: those rows need the new kinds.
    _swap(OLD)
