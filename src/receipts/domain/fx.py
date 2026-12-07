"""Indicative foreign-currency prices (D56). Display only.

Money is charged, refunded, recorded in the ledger and hashed into receipts in Indian rupees
(paise), exactly as before. These fixed sample rates only help a customer read a price; they
are not live rates and are never stored in a receipt.
"""

from __future__ import annotations

RATES_AS_OF = "7 Dec 2026"
# Indian rupees per unit. Fixed sample rates, not live.
RATES = {"USD": 85.0, "EUR": 92.0, "GBP": 108.0}
SYMBOLS = {"USD": "US$", "EUR": "€", "GBP": "£"}
NOTE = (f"Indicative only, at fixed sample rates ({RATES_AS_OF}: US$1 = ₹{RATES['USD']:g}, "
        f"€1 = ₹{RATES['EUR']:g}, £1 = ₹{RATES['GBP']:g}). Charges and refunds are in rupees.")


def convert(paise: int) -> dict[str, float]:
    rupees = int(paise) / 100
    return {cur: round(rupees / rate, 2) for cur, rate in RATES.items()}


def text(paise: int) -> str:
    """'≈ US$356 · €329 · £280'"""
    vals = convert(paise)
    return "≈ " + " · ".join(f"{SYMBOLS[c]}{vals[c]:,.0f}" for c in RATES)
