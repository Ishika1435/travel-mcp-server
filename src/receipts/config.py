"""Settings read from the environment."""

from __future__ import annotations

import os
from datetime import date
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

# Sample inventory window (D8): travel dates covered by the seed.
WINDOW_START = date(2026, 12, 1)
WINDOW_END = date(2027, 3, 31)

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
