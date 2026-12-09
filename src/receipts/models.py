"""Database tables. The initial migration mirrors this file exactly
(tests/unit/test_migrations.py checks that the two match).

S2 uses cities, inventory, quotes, quote_lines and seed_meta. The rest are created now
so that S3 to S5 only add code, not schema rewrites (D3, D4, D5, D10).
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Identity,
    Index,
    Integer,
    MetaData,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMING = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

KINDS = "kind IN ('flight','stay','activity','train','bus','cab')"  # D58: + ground transport


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)


def _ts(nullable: bool = False, default_now: bool = False) -> Any:
    return mapped_column(
        DateTime(timezone=True),
        nullable=nullable,
        server_default=func.now() if default_now else None,
    )


# --- reference + inventory -------------------------------------------------


class SeedMeta(Base):
    __tablename__ = "seed_meta"
    key: Mapped[str] = mapped_column(String(40), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = _ts(default_now=True)


class City(Base):
    __tablename__ = "cities"
    # D49: names repeat across countries (Barcelona, Santiago), so the pair is unique.
    __table_args__ = (UniqueConstraint("name", "country_code"),)
    code: Mapped[str] = mapped_column(String(3), primary_key=True)
    name: Mapped[str] = mapped_column(String(60))
    state: Mapped[str] = mapped_column(String(60))
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    country: Mapped[str] = mapped_column(String(60), server_default="India")
    country_code: Mapped[str] = mapped_column(String(2), server_default="IN")
    tz: Mapped[str] = mapped_column(String(40), server_default="Asia/Kolkata")
    tier: Mapped[str] = mapped_column(String(10), server_default="major")


class InventoryScope(Base):
    """D49: one row per generated slice of inventory (a route-day, a city-night or a
    city-day). Its rows are written once, deterministically, and never changed."""
    __tablename__ = "inventory_scopes"
    scope: Mapped[str] = mapped_column(String(60), primary_key=True)
    gen_version: Mapped[int] = mapped_column(Integer)
    rows: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = _ts(default_now=True)


class Inventory(Base):
    __tablename__ = "inventory"
    __table_args__ = (
        CheckConstraint(KINDS, name="kind"),
        CheckConstraint("price_paise > 0", name="price_positive"),
        CheckConstraint(
            "capacity_left >= 0 AND capacity_left <= capacity_total", name="capacity"
        ),
        CheckConstraint("kind <> 'flight' OR origin_code IS NOT NULL", name="flight_origin"),
        CheckConstraint("ends_at > starts_at", name="time_order"),
        Index(None, "kind", "origin_code", "city_code", "starts_at"),
        Index(None, "kind", "city_code", "starts_at"),
        Index(None, "product_code", "starts_at"),
    )
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    kind: Mapped[str] = mapped_column(String(10))
    provider: Mapped[str] = mapped_column(String(20), server_default="synthetic")
    product_code: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(120))
    city_code: Mapped[str] = mapped_column(ForeignKey("cities.code"))
    origin_code: Mapped[str | None] = mapped_column(ForeignKey("cities.code"), nullable=True)
    starts_at: Mapped[datetime] = _ts()
    ends_at: Mapped[datetime] = _ts()
    price_paise: Mapped[int] = mapped_column(BigInteger)
    capacity_total: Mapped[int] = mapped_column(Integer)
    capacity_left: Mapped[int] = mapped_column(Integer)
    rating: Mapped[Decimal | None] = mapped_column(Numeric(2, 1), nullable=True)
    attrs: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")


class Quote(Base):
    __tablename__ = "quotes"
    __table_args__ = (
        CheckConstraint(KINDS, name="kind"),
        CheckConstraint("units > 0", name="units_positive"),
        CheckConstraint("price_paise > 0", name="price_positive"),
        Index(None, "expires_at"),
    )
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    kind: Mapped[str] = mapped_column(String(10))
    product_code: Mapped[str] = mapped_column(String(20))
    units: Mapped[int] = mapped_column(Integer)
    price_paise: Mapped[int] = mapped_column(BigInteger)
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    created_at: Mapped[datetime] = _ts(default_now=True)
    expires_at: Mapped[datetime] = _ts()


class QuoteLine(Base):
    __tablename__ = "quote_lines"
    quote_id: Mapped[str] = mapped_column(
        ForeignKey("quotes.id", ondelete="CASCADE"), primary_key=True
    )
    inventory_id: Mapped[str] = mapped_column(ForeignKey("inventory.id"), primary_key=True)
    unit_price_paise: Mapped[int] = mapped_column(BigInteger)
    units: Mapped[int] = mapped_column(Integer)


# --- trips, bookings, proof (used from S3) --------------------------------


class Trip(Base):
    __tablename__ = "trips"
    __table_args__ = (
        CheckConstraint("budget_paise >= 0", name="budget_nonnegative"),
        CheckConstraint("status IN ('active','closed')", name="status"),
    )
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    budget_paise: Mapped[int] = mapped_column(BigInteger)
    preferences: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    status: Mapped[str] = mapped_column(String(10), server_default="active")
    version: Mapped[int] = mapped_column(Integer, server_default="1")
    created_at: Mapped[datetime] = _ts(default_now=True)
    updated_at: Mapped[datetime] = _ts(default_now=True)


class Booking(Base):
    __tablename__ = "bookings"
    __table_args__ = (
        CheckConstraint(
            "status IN ('confirmed','cancelled','disrupted','replaced')", name="status"
        ),
        CheckConstraint(KINDS, name="kind"),
        UniqueConstraint("trip_id", "quote_id"),  # D10 idempotency
        Index(None, "trip_id"),
        Index(None, "quote_id"),  # D48: the expired-quote purge looks bookings up by quote
    )
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    trip_id: Mapped[str] = mapped_column(ForeignKey("trips.id", ondelete="CASCADE"))
    quote_id: Mapped[str] = mapped_column(ForeignKey("quotes.id"))
    kind: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(12), server_default="confirmed")
    total_paise: Mapped[int] = mapped_column(BigInteger)
    version: Mapped[int] = mapped_column(Integer, server_default="1")
    created_at: Mapped[datetime] = _ts(default_now=True)
    updated_at: Mapped[datetime] = _ts(default_now=True)


class BookingLine(Base):
    __tablename__ = "booking_lines"
    booking_id: Mapped[str] = mapped_column(
        ForeignKey("bookings.id", ondelete="CASCADE"), primary_key=True
    )
    inventory_id: Mapped[str] = mapped_column(ForeignKey("inventory.id"), primary_key=True)
    unit_price_paise: Mapped[int] = mapped_column(BigInteger)
    units: Mapped[int] = mapped_column(Integer)


class TripItem(Base):
    __tablename__ = "trip_items"
    __table_args__ = (
        CheckConstraint(KINDS, name="kind"),
        CheckConstraint(
            "status IN ('booked','cancelled','disrupted','repaired','unrepaired')",
            name="status",
        ),
        Index(None, "trip_id"),
        Index(None, "depends_on"),
        Index(None, "booking_id"),  # D48
    )
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    trip_id: Mapped[str] = mapped_column(ForeignKey("trips.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(12), server_default="booked")
    booking_id: Mapped[str | None] = mapped_column(ForeignKey("bookings.id"), nullable=True)
    depends_on: Mapped[str | None] = mapped_column(
        ForeignKey("trip_items.id", ondelete="SET NULL"), nullable=True
    )
    label: Mapped[str] = mapped_column(String(160))
    city_code: Mapped[str] = mapped_column(ForeignKey("cities.code"))
    starts_at: Mapped[datetime] = _ts()
    ends_at: Mapped[datetime] = _ts()
    created_at: Mapped[datetime] = _ts(default_now=True)


class Receipt(Base):
    __tablename__ = "receipts"
    __table_args__ = (
        UniqueConstraint("trip_id", "seq"),
        UniqueConstraint("hash"),
        Index(None, "booking_id"),  # D48: receipt of a booking (summary, regret window)
    )
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    trip_id: Mapped[str] = mapped_column(ForeignKey("trips.id", ondelete="CASCADE"))
    seq: Mapped[int] = mapped_column(Integer)
    action: Mapped[str] = mapped_column(String(20))
    booking_id: Mapped[str | None] = mapped_column(ForeignKey("bookings.id"), nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = _ts(default_now=True)


class Preview(Base):
    __tablename__ = "previews"
    __table_args__ = (
        CheckConstraint("action IN ('book','change','cancel')", name="action"),
        Index(None, "trip_id"),
    )
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    trip_id: Mapped[str] = mapped_column(ForeignKey("trips.id", ondelete="CASCADE"))
    trip_version: Mapped[int] = mapped_column(Integer)
    action: Mapped[str] = mapped_column(String(10))
    target_booking_id: Mapped[str | None] = mapped_column(
        ForeignKey("bookings.id"), nullable=True
    )
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    net_paise: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = _ts(default_now=True)
    expires_at: Mapped[datetime] = _ts()
    consumed_at: Mapped[datetime | None] = _ts(nullable=True)
    result_receipt_id: Mapped[str | None] = mapped_column(
        ForeignKey("receipts.id"), nullable=True
    )


class LedgerEntry(Base):
    __tablename__ = "ledger_entries"
    __table_args__ = (
        CheckConstraint("entry_type IN ('charge','refund')", name="entry_type"),
        CheckConstraint("amount_paise > 0", name="amount_positive"),
        Index(None, "trip_id"),
        Index(None, "receipt_id"),  # D48: ledger_snapshot of one receipt
    )
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    trip_id: Mapped[str] = mapped_column(ForeignKey("trips.id", ondelete="CASCADE"))
    # Deferred so entries can be written and re-read before their receipt is inserted (D20).
    receipt_id: Mapped[str] = mapped_column(
        ForeignKey("receipts.id", deferrable=True, initially="DEFERRED")
    )
    booking_id: Mapped[str | None] = mapped_column(ForeignKey("bookings.id"), nullable=True)
    entry_type: Mapped[str] = mapped_column(String(10))
    amount_paise: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = _ts(default_now=True)


class Disruption(Base):
    __tablename__ = "disruptions"
    __table_args__ = (Index(None, "trip_id"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    trip_id: Mapped[str] = mapped_column(ForeignKey("trips.id", ondelete="CASCADE"))
    trip_item_id: Mapped[str] = mapped_column(
        ForeignKey("trip_items.id", ondelete="CASCADE")
    )
    kind: Mapped[str] = mapped_column(String(30))
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    repair_summary: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = _ts(default_now=True)
    repaired_at: Mapped[datetime | None] = _ts(nullable=True)


# --- booking confirmation email (D51) ---------------------------------------------------


class TripContact(Base):
    """An email address the customer consented to for this trip's confirmations. Never part
    of a receipt; deleted with the trip, on reset, or when consent is withdrawn."""
    __tablename__ = "trip_contacts"
    trip_id: Mapped[str] = mapped_column(ForeignKey("trips.id", ondelete="CASCADE"),
                                         primary_key=True)
    email: Mapped[str] = mapped_column(String(254))
    email_hash: Mapped[str] = mapped_column(String(64))
    consent_at: Mapped[datetime] = _ts()
    consent_version: Mapped[str] = mapped_column(String(20))
    addresses_used: Mapped[int] = mapped_column(Integer, server_default="1")
    created_at: Mapped[datetime] = _ts(default_now=True)


class EmailOutbox(Base):
    """One confirmation per receipt and template, queued in the same transaction as the
    booking and sent after commit by the worker."""
    __tablename__ = "email_outbox"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued','sending','sent','failed','skipped','logged')", name="status"),
        UniqueConstraint("receipt_id", "template"),
        Index(None, "status", "next_attempt_at"),
        Index(None, "email_hash", "created_at"),
        Index(None, "trip_id"),
    )
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    trip_id: Mapped[str] = mapped_column(ForeignKey("trips.id", ondelete="CASCADE"))
    receipt_id: Mapped[str] = mapped_column(ForeignKey("receipts.id", ondelete="CASCADE"))
    template: Mapped[str] = mapped_column(String(20))
    to_email: Mapped[str] = mapped_column(String(254))
    email_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(12), server_default="queued")
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    next_attempt_at: Mapped[datetime] = _ts(default_now=True)
    last_error: Mapped[str | None] = mapped_column(String(200), nullable=True)
    provider_message_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = _ts(default_now=True)
    sent_at: Mapped[datetime | None] = _ts(nullable=True)
