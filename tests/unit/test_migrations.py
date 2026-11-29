"""The initial migration builds exactly the schema in receipts.models."""

from __future__ import annotations

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Engine, inspect

from receipts.models import Base


def test_migration_matches_models(migrated: Engine):
    with migrated.connect() as conn:
        ctx = MigrationContext.configure(conn)
        diff = compare_metadata(ctx, Base.metadata)
    assert diff == [], f"models and migration differ: {diff}"


def test_all_tables_exist(migrated: Engine):
    tables = set(inspect(migrated).get_table_names())
    expected = {
        "cities", "inventory", "quotes", "quote_lines", "seed_meta", "trips", "bookings",
        "booking_lines", "trip_items", "receipts", "previews", "ledger_entries", "disruptions",
    }
    assert expected <= tables


def test_capacity_cannot_go_negative(migrated: Engine):
    """D9 relies on the CHECK constraint as a last line of defence."""
    import pytest
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError

    with migrated.connect() as conn:
        trans = conn.begin()
        conn.execute(text(
            "INSERT INTO cities (code, name, state, lat, lon) VALUES ('ZZZ','Testpur','Test',0,0)"
        ))
        with pytest.raises(IntegrityError):
            conn.execute(text(
                "INSERT INTO inventory (id, kind, product_code, title, city_code, starts_at, "
                "ends_at, price_paise, capacity_total, capacity_left) VALUES ('x','activity',"
                "'p','t','ZZZ', now(), now() + interval '1 hour', 100, 1, -1)"
            ))
        trans.rollback()
