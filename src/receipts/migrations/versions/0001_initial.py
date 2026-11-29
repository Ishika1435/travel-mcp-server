"""Initial schema: inventory, quotes, trips, bookings, receipts, ledger (D16, D17).

Revision ID: 0001
Revises:
Create Date: 2026-11-30
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy import Text
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('cities',
    sa.Column('code', sa.String(length=3), nullable=False),
    sa.Column('name', sa.String(length=40), nullable=False),
    sa.Column('state', sa.String(length=40), nullable=False),
    sa.Column('lat', sa.Float(), nullable=False),
    sa.Column('lon', sa.Float(), nullable=False),
    sa.PrimaryKeyConstraint('code', name=op.f('pk_cities')),
    sa.UniqueConstraint('name', name=op.f('uq_cities_name'))
    )
    op.create_table('quotes',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('kind', sa.String(length=10), nullable=False),
    sa.Column('product_code', sa.String(length=20), nullable=False),
    sa.Column('units', sa.Integer(), nullable=False),
    sa.Column('price_paise', sa.BigInteger(), nullable=False),
    sa.Column('params', postgresql.JSONB(astext_type=Text()), server_default='{}', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint("kind IN ('flight','stay','activity')", name=op.f('ck_quotes_kind')),
    sa.CheckConstraint('price_paise > 0', name=op.f('ck_quotes_price_positive')),
    sa.CheckConstraint('units > 0', name=op.f('ck_quotes_units_positive')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_quotes'))
    )
    op.create_index(op.f('ix_quotes_expires_at'), 'quotes', ['expires_at'], unique=False)
    op.create_table('seed_meta',
    sa.Column('key', sa.String(length=40), nullable=False),
    sa.Column('value', sa.Text(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('key', name=op.f('pk_seed_meta'))
    )
    op.create_table('trips',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('budget_paise', sa.BigInteger(), nullable=False),
    sa.Column('preferences', postgresql.JSONB(astext_type=Text()), server_default='{}', nullable=False),
    sa.Column('status', sa.String(length=10), server_default='active', nullable=False),
    sa.Column('version', sa.Integer(), server_default='1', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("status IN ('active','closed')", name=op.f('ck_trips_status')),
    sa.CheckConstraint('budget_paise >= 0', name=op.f('ck_trips_budget_nonnegative')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_trips'))
    )
    op.create_table('bookings',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('trip_id', sa.String(length=32), nullable=False),
    sa.Column('quote_id', sa.String(length=32), nullable=False),
    sa.Column('kind', sa.String(length=10), nullable=False),
    sa.Column('status', sa.String(length=12), server_default='confirmed', nullable=False),
    sa.Column('total_paise', sa.BigInteger(), nullable=False),
    sa.Column('version', sa.Integer(), server_default='1', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("kind IN ('flight','stay','activity')", name=op.f('ck_bookings_kind')),
    sa.CheckConstraint("status IN ('confirmed','cancelled','disrupted','replaced')", name=op.f('ck_bookings_status')),
    sa.ForeignKeyConstraint(['quote_id'], ['quotes.id'], name=op.f('fk_bookings_quote_id_quotes')),
    sa.ForeignKeyConstraint(['trip_id'], ['trips.id'], name=op.f('fk_bookings_trip_id_trips'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_bookings')),
    sa.UniqueConstraint('trip_id', 'quote_id', name=op.f('uq_bookings_trip_id_quote_id'))
    )
    op.create_index(op.f('ix_bookings_trip_id'), 'bookings', ['trip_id'], unique=False)
    op.create_table('inventory',
    sa.Column('id', sa.String(length=40), nullable=False),
    sa.Column('kind', sa.String(length=10), nullable=False),
    sa.Column('provider', sa.String(length=20), server_default='synthetic', nullable=False),
    sa.Column('product_code', sa.String(length=20), nullable=False),
    sa.Column('title', sa.String(length=120), nullable=False),
    sa.Column('city_code', sa.String(length=3), nullable=False),
    sa.Column('origin_code', sa.String(length=3), nullable=True),
    sa.Column('starts_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('ends_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('price_paise', sa.BigInteger(), nullable=False),
    sa.Column('capacity_total', sa.Integer(), nullable=False),
    sa.Column('capacity_left', sa.Integer(), nullable=False),
    sa.Column('rating', sa.Numeric(precision=2, scale=1), nullable=True),
    sa.Column('attrs', postgresql.JSONB(astext_type=Text()), server_default='{}', nullable=False),
    sa.CheckConstraint("kind <> 'flight' OR origin_code IS NOT NULL", name=op.f('ck_inventory_flight_origin')),
    sa.CheckConstraint("kind IN ('flight','stay','activity')", name=op.f('ck_inventory_kind')),
    sa.CheckConstraint('capacity_left >= 0 AND capacity_left <= capacity_total', name=op.f('ck_inventory_capacity')),
    sa.CheckConstraint('ends_at > starts_at', name=op.f('ck_inventory_time_order')),
    sa.CheckConstraint('price_paise > 0', name=op.f('ck_inventory_price_positive')),
    sa.ForeignKeyConstraint(['city_code'], ['cities.code'], name=op.f('fk_inventory_city_code_cities')),
    sa.ForeignKeyConstraint(['origin_code'], ['cities.code'], name=op.f('fk_inventory_origin_code_cities')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_inventory'))
    )
    op.create_index(op.f('ix_inventory_kind_city_code_starts_at'), 'inventory', ['kind', 'city_code', 'starts_at'], unique=False)
    op.create_index(op.f('ix_inventory_kind_origin_code_city_code_starts_at'), 'inventory', ['kind', 'origin_code', 'city_code', 'starts_at'], unique=False)
    op.create_index(op.f('ix_inventory_product_code_starts_at'), 'inventory', ['product_code', 'starts_at'], unique=False)
    op.create_table('booking_lines',
    sa.Column('booking_id', sa.String(length=32), nullable=False),
    sa.Column('inventory_id', sa.String(length=40), nullable=False),
    sa.Column('unit_price_paise', sa.BigInteger(), nullable=False),
    sa.Column('units', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['booking_id'], ['bookings.id'], name=op.f('fk_booking_lines_booking_id_bookings'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['inventory_id'], ['inventory.id'], name=op.f('fk_booking_lines_inventory_id_inventory')),
    sa.PrimaryKeyConstraint('booking_id', 'inventory_id', name=op.f('pk_booking_lines'))
    )
    op.create_table('quote_lines',
    sa.Column('quote_id', sa.String(length=32), nullable=False),
    sa.Column('inventory_id', sa.String(length=40), nullable=False),
    sa.Column('unit_price_paise', sa.BigInteger(), nullable=False),
    sa.Column('units', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['inventory_id'], ['inventory.id'], name=op.f('fk_quote_lines_inventory_id_inventory')),
    sa.ForeignKeyConstraint(['quote_id'], ['quotes.id'], name=op.f('fk_quote_lines_quote_id_quotes'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('quote_id', 'inventory_id', name=op.f('pk_quote_lines'))
    )
    op.create_table('receipts',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('trip_id', sa.String(length=32), nullable=False),
    sa.Column('seq', sa.Integer(), nullable=False),
    sa.Column('action', sa.String(length=20), nullable=False),
    sa.Column('booking_id', sa.String(length=32), nullable=True),
    sa.Column('payload', postgresql.JSONB(astext_type=Text()), nullable=False),
    sa.Column('prev_hash', sa.String(length=64), nullable=False),
    sa.Column('hash', sa.String(length=64), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['booking_id'], ['bookings.id'], name=op.f('fk_receipts_booking_id_bookings')),
    sa.ForeignKeyConstraint(['trip_id'], ['trips.id'], name=op.f('fk_receipts_trip_id_trips'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_receipts')),
    sa.UniqueConstraint('hash', name=op.f('uq_receipts_hash')),
    sa.UniqueConstraint('trip_id', 'seq', name=op.f('uq_receipts_trip_id_seq'))
    )
    op.create_table('trip_items',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('trip_id', sa.String(length=32), nullable=False),
    sa.Column('kind', sa.String(length=10), nullable=False),
    sa.Column('status', sa.String(length=12), server_default='booked', nullable=False),
    sa.Column('booking_id', sa.String(length=32), nullable=True),
    sa.Column('depends_on', sa.String(length=32), nullable=True),
    sa.Column('label', sa.String(length=160), nullable=False),
    sa.Column('city_code', sa.String(length=3), nullable=False),
    sa.Column('starts_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('ends_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("kind IN ('flight','stay','activity')", name=op.f('ck_trip_items_kind')),
    sa.CheckConstraint("status IN ('booked','cancelled','disrupted','repaired','unrepaired')", name=op.f('ck_trip_items_status')),
    sa.ForeignKeyConstraint(['booking_id'], ['bookings.id'], name=op.f('fk_trip_items_booking_id_bookings')),
    sa.ForeignKeyConstraint(['city_code'], ['cities.code'], name=op.f('fk_trip_items_city_code_cities')),
    sa.ForeignKeyConstraint(['depends_on'], ['trip_items.id'], name=op.f('fk_trip_items_depends_on_trip_items'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['trip_id'], ['trips.id'], name=op.f('fk_trip_items_trip_id_trips'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_trip_items'))
    )
    op.create_index(op.f('ix_trip_items_depends_on'), 'trip_items', ['depends_on'], unique=False)
    op.create_index(op.f('ix_trip_items_trip_id'), 'trip_items', ['trip_id'], unique=False)
    op.create_table('disruptions',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('trip_id', sa.String(length=32), nullable=False),
    sa.Column('trip_item_id', sa.String(length=32), nullable=False),
    sa.Column('kind', sa.String(length=30), nullable=False),
    sa.Column('details', postgresql.JSONB(astext_type=Text()), server_default='{}', nullable=False),
    sa.Column('repair_summary', postgresql.JSONB(astext_type=Text()), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('repaired_at', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['trip_id'], ['trips.id'], name=op.f('fk_disruptions_trip_id_trips'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['trip_item_id'], ['trip_items.id'], name=op.f('fk_disruptions_trip_item_id_trip_items'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_disruptions'))
    )
    op.create_index(op.f('ix_disruptions_trip_id'), 'disruptions', ['trip_id'], unique=False)
    op.create_table('ledger_entries',
    sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
    sa.Column('trip_id', sa.String(length=32), nullable=False),
    sa.Column('receipt_id', sa.String(length=32), nullable=False),
    sa.Column('booking_id', sa.String(length=32), nullable=True),
    sa.Column('entry_type', sa.String(length=10), nullable=False),
    sa.Column('amount_paise', sa.BigInteger(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("entry_type IN ('charge','refund')", name=op.f('ck_ledger_entries_entry_type')),
    sa.CheckConstraint('amount_paise > 0', name=op.f('ck_ledger_entries_amount_positive')),
    sa.ForeignKeyConstraint(['booking_id'], ['bookings.id'], name=op.f('fk_ledger_entries_booking_id_bookings')),
    sa.ForeignKeyConstraint(['receipt_id'], ['receipts.id'], name=op.f('fk_ledger_entries_receipt_id_receipts')),
    sa.ForeignKeyConstraint(['trip_id'], ['trips.id'], name=op.f('fk_ledger_entries_trip_id_trips'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_ledger_entries'))
    )
    op.create_index(op.f('ix_ledger_entries_trip_id'), 'ledger_entries', ['trip_id'], unique=False)
    op.create_table('previews',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('trip_id', sa.String(length=32), nullable=False),
    sa.Column('trip_version', sa.Integer(), nullable=False),
    sa.Column('action', sa.String(length=10), nullable=False),
    sa.Column('target_booking_id', sa.String(length=32), nullable=True),
    sa.Column('payload', postgresql.JSONB(astext_type=Text()), nullable=False),
    sa.Column('net_paise', sa.BigInteger(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('consumed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('result_receipt_id', sa.String(length=32), nullable=True),
    sa.CheckConstraint("action IN ('book','change','cancel')", name=op.f('ck_previews_action')),
    sa.ForeignKeyConstraint(['result_receipt_id'], ['receipts.id'], name=op.f('fk_previews_result_receipt_id_receipts')),
    sa.ForeignKeyConstraint(['target_booking_id'], ['bookings.id'], name=op.f('fk_previews_target_booking_id_bookings')),
    sa.ForeignKeyConstraint(['trip_id'], ['trips.id'], name=op.f('fk_previews_trip_id_trips'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_previews'))
    )
    op.create_index(op.f('ix_previews_trip_id'), 'previews', ['trip_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_previews_trip_id'), table_name='previews')
    op.drop_table('previews')
    op.drop_index(op.f('ix_ledger_entries_trip_id'), table_name='ledger_entries')
    op.drop_table('ledger_entries')
    op.drop_index(op.f('ix_disruptions_trip_id'), table_name='disruptions')
    op.drop_table('disruptions')
    op.drop_index(op.f('ix_trip_items_trip_id'), table_name='trip_items')
    op.drop_index(op.f('ix_trip_items_depends_on'), table_name='trip_items')
    op.drop_table('trip_items')
    op.drop_table('receipts')
    op.drop_table('quote_lines')
    op.drop_table('booking_lines')
    op.drop_index(op.f('ix_inventory_product_code_starts_at'), table_name='inventory')
    op.drop_index(op.f('ix_inventory_kind_origin_code_city_code_starts_at'), table_name='inventory')
    op.drop_index(op.f('ix_inventory_kind_city_code_starts_at'), table_name='inventory')
    op.drop_table('inventory')
    op.drop_index(op.f('ix_bookings_trip_id'), table_name='bookings')
    op.drop_table('bookings')
    op.drop_table('trips')
    op.drop_table('seed_meta')
    op.drop_index(op.f('ix_quotes_expires_at'), table_name='quotes')
    op.drop_table('quotes')
    op.drop_table('cities')
