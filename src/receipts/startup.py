"""Run before the web server on every deploy (D18): migrate, then seed if needed.

A Postgres advisory lock makes this safe if two instances ever start at once.
"""

from __future__ import annotations

import logging
import sys
import time

from sqlalchemy import text
from sqlalchemy.orm import Session

from receipts.db import get_engine
from receipts.migrate import upgrade_head
from receipts.seed import seed_if_needed

LOCK_KEY = 4242
log = logging.getLogger("receipts.startup")


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    started = time.perf_counter()
    engine = get_engine()
    with engine.connect() as conn:
        # Startup can take longer than the 3s statement timeout used for tool calls.
        conn.execute(text("SET statement_timeout = 0"))
        conn.execute(text("SELECT pg_advisory_lock(:k)"), {"k": LOCK_KEY})
        try:
            upgrade_head(conn)
            conn.commit()
            with Session(bind=conn) as session:
                result = seed_if_needed(session)
                session.commit()
            log.info("seed %s: %s rows, checksum %s", result["action"], result["rows"],
                     result["checksum"][:12])
        finally:
            conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": LOCK_KEY})
            conn.commit()
    log.info("startup finished in %.1fs", time.perf_counter() - started)
    return 0


if __name__ == "__main__":
    sys.exit(main())
