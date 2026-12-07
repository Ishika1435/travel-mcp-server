"""Settings read from the environment."""

from __future__ import annotations

import os
from datetime import date
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

# Legacy seed window (D8): travel dates the original 10-city seed pre-generates.
WINDOW_START = date(2026, 12, 1)
WINDOW_END = date(2027, 3, 31)
# D49: bookable dates roll forward: today up to HORIZON_DAYS ahead. Inventory outside the
# legacy seed is generated on demand, deterministically, the first time it is searched.
HORIZON_DAYS = int(os.environ.get("HORIZON_DAYS", "365"))
GEN_SEED = 20261207
GEN_VERSION = 1

QUOTE_TTL_MINUTES = 15
STATEMENT_TIMEOUT_MS = 3000


def database_url() -> str:
    """Return a SQLAlchemy URL using the psycopg 3 driver.

    Render and most hosts hand out postgres:// or postgresql:// URLs.
    """
    url = os.environ.get("DATABASE_URL", "")
    if not url:
        raise RuntimeError("DATABASE_URL is not set")
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


PUBLIC_URL = os.environ.get("PUBLIC_URL", "https://receipts-mcp.onrender.com").rstrip("/")


def receipt_page_url(receipt_id: str) -> str:
    """Read-only web page for a receipt (D30)."""
    return f"{PUBLIC_URL}/receipt/{receipt_id}"
