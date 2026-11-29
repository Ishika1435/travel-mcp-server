"""Receipts are append-only; ledger -> receipt FK is deferred (D20).

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-30
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

FK = "fk_ledger_entries_receipt_id_receipts"


def upgrade() -> None:
    op.drop_constraint(FK, "ledger_entries", type_="foreignkey")
    op.create_foreign_key(
        FK, "ledger_entries", "receipts", ["receipt_id"], ["id"],
        deferrable=True, initially="DEFERRED",
    )
    op.execute("""
        CREATE FUNCTION receipts_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'receipts are append-only: receipt % cannot be changed', OLD.id;
        END
        $$
    """)
    op.execute("""
        CREATE TRIGGER receipts_no_update BEFORE UPDATE ON receipts
        FOR EACH ROW EXECUTE FUNCTION receipts_append_only()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS receipts_no_update ON receipts")
    op.execute("DROP FUNCTION IF EXISTS receipts_append_only()")
    op.drop_constraint(FK, "ledger_entries", type_="foreignkey")
    op.create_foreign_key(FK, "ledger_entries", "receipts", ["receipt_id"], ["id"])
