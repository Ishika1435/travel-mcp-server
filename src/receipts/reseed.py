"""Global reseed (D6, D18): wipe every trip and booking, then reload the inventory.

Not an MCP tool. Run by hand, e.g. from the Render shell:
    python -m receipts.reseed --yes
"""

from __future__ import annotations

import argparse
import sys

from sqlalchemy import text

from receipts.db import session_scope
from receipts.models import Base
from receipts.seed import generate, load


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--yes", action="store_true", help="really delete all trips and bookings")
    args = parser.parse_args(argv)
    if not args.yes:
        print("This deletes ALL trips, bookings, receipts and quotes. Re-run with --yes.")
        return 1
    tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
    with session_scope() as s:
        s.execute(text("SET LOCAL statement_timeout = 0"))
        s.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
        rows = generate()
        load(s, rows)
    print(f"Reseeded {len(rows)} inventory rows; all trips removed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
