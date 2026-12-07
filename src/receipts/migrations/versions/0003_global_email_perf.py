"""Global cities, generated inventory scopes, confirmation email, missing indexes.

D48: indexes for lookups that ran without one (receipts by booking, ledger entries by
receipt, trip items by booking, bookings by quote).
D49: cities get a country, time zone and tier; a name is unique per country; generated
inventory is tracked by scope.
D51: consented contact addresses and the email outbox.

Only adds: no existing row, receipt or money column changes, so every existing receipt
still verifies. Existing cities are the 10 Indian ones, backfilled by the column defaults.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-07
"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def _ts(name: str, nullable: bool = False, default_now: bool = False) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable,
                     server_default=sa.func.now() if default_now else None)


def upgrade() -> None:
    # --- cities (D49) ---
    op.alter_column("cities", "name", type_=sa.String(60), existing_nullable=False)
    op.alter_column("cities", "state", type_=sa.String(60), existing_nullable=False)
    op.add_column("cities", sa.Column("country", sa.String(60), nullable=False,
                                      server_default="India"))
    op.add_column("cities", sa.Column("country_code", sa.String(2), nullable=False,
                                      server_default="IN"))
    op.add_column("cities", sa.Column("tz", sa.String(40), nullable=False,
                                      server_default="Asia/Kolkata"))
    op.add_column("cities", sa.Column("tier", sa.String(10), nullable=False,
                                      server_default="major"))
    op.drop_constraint("uq_cities_name", "cities", type_="unique")
    op.create_unique_constraint("uq_cities_name_country_code", "cities", ["name", "country_code"])

    op.create_table(
        "inventory_scopes",
        sa.Column("scope", sa.String(60), nullable=False),
        sa.Column("gen_version", sa.Integer(), nullable=False),
        sa.Column("rows", sa.Integer(), nullable=False),
        _ts("created_at", default_now=True),
        sa.PrimaryKeyConstraint("scope", name="pk_inventory_scopes"),
    )

    # --- indexes (D48) ---
    op.create_index("ix_receipts_booking_id", "receipts", ["booking_id"])
    op.create_index("ix_ledger_entries_receipt_id", "ledger_entries", ["receipt_id"])
    op.create_index("ix_trip_items_booking_id", "trip_items", ["booking_id"])
    op.create_index("ix_bookings_quote_id", "bookings", ["quote_id"])

    # --- email (D51) ---
    op.create_table(
        "trip_contacts",
        sa.Column("trip_id", sa.String(32), nullable=False),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("email_hash", sa.String(64), nullable=False),
        _ts("consent_at"),
        sa.Column("consent_version", sa.String(20), nullable=False),
        sa.Column("addresses_used", sa.Integer(), nullable=False, server_default="1"),
        _ts("created_at", default_now=True),
        sa.ForeignKeyConstraint(["trip_id"], ["trips.id"], ondelete="CASCADE",
                                name="fk_trip_contacts_trip_id_trips"),
        sa.PrimaryKeyConstraint("trip_id", name="pk_trip_contacts"),
    )
    op.create_table(
        "email_outbox",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("trip_id", sa.String(32), nullable=False),
        sa.Column("receipt_id", sa.String(32), nullable=False),
        sa.Column("template", sa.String(20), nullable=False),
        sa.Column("to_email", sa.String(254), nullable=False),
        sa.Column("email_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(12), nullable=False, server_default="queued"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        _ts("next_attempt_at", default_now=True),
        sa.Column("last_error", sa.String(200), nullable=True),
        sa.Column("provider_message_id", sa.String(120), nullable=True),
        _ts("created_at", default_now=True),
        _ts("sent_at", nullable=True),
        sa.CheckConstraint("status IN ('queued','sending','sent','failed','skipped','logged')",
                           name="ck_email_outbox_status"),
        sa.ForeignKeyConstraint(["trip_id"], ["trips.id"], ondelete="CASCADE",
                                name="fk_email_outbox_trip_id_trips"),
        sa.ForeignKeyConstraint(["receipt_id"], ["receipts.id"], ondelete="CASCADE",
                                name="fk_email_outbox_receipt_id_receipts"),
        sa.PrimaryKeyConstraint("id", name="pk_email_outbox"),
        sa.UniqueConstraint("receipt_id", "template", name="uq_email_outbox_receipt_id_template"),
    )
    op.create_index("ix_email_outbox_status_next_attempt_at", "email_outbox",
                    ["status", "next_attempt_at"])
    op.create_index("ix_email_outbox_email_hash_created_at", "email_outbox",
                    ["email_hash", "created_at"])
    op.create_index("ix_email_outbox_trip_id", "email_outbox", ["trip_id"])


def downgrade() -> None:
    op.drop_table("email_outbox")
    op.drop_table("trip_contacts")
    op.drop_index("ix_bookings_quote_id", "bookings")
    op.drop_index("ix_trip_items_booking_id", "trip_items")
    op.drop_index("ix_ledger_entries_receipt_id", "ledger_entries")
    op.drop_index("ix_receipts_booking_id", "receipts")
    op.drop_table("inventory_scopes")
    op.drop_constraint("uq_cities_name_country_code", "cities", type_="unique")
    op.create_unique_constraint("uq_cities_name", "cities", ["name"])
    for col in ("tier", "tz", "country_code", "country"):
        op.drop_column("cities", col)
    op.alter_column("cities", "state", type_=sa.String(40), existing_nullable=False)
    op.alter_column("cities", "name", type_=sa.String(40), existing_nullable=False)
