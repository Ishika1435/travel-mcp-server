"""Hash-chained receipts (D5, D20).

hash = sha256(prev_hash + "\n" + canonical_json(payload)); the chain is per trip and
starts at sha256("genesis:" + trip_id). Payloads hold only ints and strings so they
round-trip through JSONB byte-for-byte.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from receipts.domain.formatting import ist, redact_trip_id
from receipts.errors import DomainError
from receipts.models import Booking, BookingLine, LedgerEntry, Receipt


def new_receipt_id() -> str:
    return "rc_" + secrets.token_urlsafe(12)


def canonical_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def genesis_hash(trip_id: str) -> str:
    return hashlib.sha256(f"genesis:{trip_id}".encode()).hexdigest()


def compute_hash(prev_hash: str, payload: dict[str, Any]) -> str:
    return hashlib.sha256(f"{prev_hash}\n{canonical_json(payload)}".encode()).hexdigest()


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def db_now(session: Session) -> datetime:
    """Transaction time from Postgres, so receipts don't depend on the app server clock."""
    return session.scalar(select(func.now()))


def _check_json_safe(value: Any, path: str = "payload") -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str):
                raise TypeError(f"{path} has a non-string key {k!r}")
            _check_json_safe(v, f"{path}.{k}")
    elif isinstance(value, list):
        for i, v in enumerate(value):
            _check_json_safe(v, f"{path}[{i}]")
    elif not (value is None or isinstance(value, (str, int, bool))) or isinstance(value, float):
        raise TypeError(f"{path} holds {type(value).__name__}; receipts allow only str/int/bool")


def issue(session: Session, *, trip_id: str, receipt_id: str, action: str,
          booking_id: str | None, body: dict[str, Any]) -> Receipt:
    """Append the next receipt to the trip's chain. Caller holds the trip row lock."""
    last = session.execute(
        select(Receipt.seq, Receipt.hash).where(Receipt.trip_id == trip_id)
        .order_by(Receipt.seq.desc()).limit(1)
    ).first()
    seq = (last.seq + 1) if last else 1
    prev = last.hash if last else genesis_hash(trip_id)
    payload = {
        "v": 1,
        "receipt_id": receipt_id,
        "trip_id": trip_id,
        "seq": seq,
        "action": action,
        "issued_at": iso(db_now(session)),
        **body,
    }
    _check_json_safe(payload)
    r = Receipt(
        id=receipt_id, trip_id=trip_id, seq=seq, action=action, booking_id=booking_id,
        payload=payload, prev_hash=prev, hash=compute_hash(prev, payload),
    )
    session.add(r)
    session.flush()
    return r


# --- snapshots built from rows re-read from the database --------------------


def booking_snapshot(session: Session, booking_id: str) -> dict[str, Any]:
    from receipts.models import Inventory

    b = session.execute(select(Booking.__table__).where(Booking.id == booking_id)).one()
    lines = session.execute(
        select(BookingLine.inventory_id, BookingLine.unit_price_paise, BookingLine.units,
               Inventory.title, Inventory.city_code, Inventory.origin_code,
               Inventory.starts_at, Inventory.ends_at)
        .join(Inventory, Inventory.id == BookingLine.inventory_id)
        .where(BookingLine.booking_id == booking_id)
        .order_by(BookingLine.inventory_id)
    ).all()
    return {
        "id": b.id,
        "quote_id": b.quote_id,
        "kind": b.kind,
        "status": b.status,
        "total_paise": int(b.total_paise),
        "created_at": iso(b.created_at),
        "item": {
            "title": lines[0].title,
            "city_code": lines[0].city_code,
            "origin_code": lines[0].origin_code,
            "starts_at": iso(min(l.starts_at for l in lines)),
            "ends_at": iso(max(l.ends_at for l in lines)),
        },
        "lines": [
            {"inventory_id": l.inventory_id, "unit_price_paise": int(l.unit_price_paise),
             "units": int(l.units)}
            for l in lines
        ],
    }


def ledger_snapshot(session: Session, receipt_id: str) -> list[dict[str, Any]]:
    rows = session.execute(
        select(LedgerEntry.id, LedgerEntry.entry_type, LedgerEntry.amount_paise,
               LedgerEntry.booking_id)
        .where(LedgerEntry.receipt_id == receipt_id).order_by(LedgerEntry.id)
    ).all()
    return [{"id": int(r.id), "entry_type": r.entry_type, "amount_paise": int(r.amount_paise),
             "booking_id": r.booking_id} for r in rows]


# --- verification ------------------------------------------------------------


def _get(session: Session, receipt_id: str) -> Receipt:
    r = session.get(Receipt, (receipt_id or "").strip())
    if r is None:
        raise DomainError(
            f"I can't find receipt '{receipt_id}'. Receipt ids look like rc_ followed by 16 "
            "characters and come back from every write (create_trip, book_item, "
            "change_booking, cancel_booking, break_my_trip, reset_demo_data).",
            ["Check the receipt_id was copied exactly",
             "Call get_ledger(trip_id) to list every receipt for the trip"],
        )
    return r


def _self_ok(r: Receipt) -> bool:
    p = r.payload or {}
    return (
        compute_hash(r.prev_hash, p) == r.hash
        and p.get("receipt_id") == r.id and p.get("trip_id") == r.trip_id
        and p.get("seq") == r.seq and p.get("action") == r.action
    )


def chain_problems(session: Session, trip_id: str, up_to_seq: int | None = None) -> list[str]:
    """Walk the trip's chain from genesis; return plain-words problems (empty = intact)."""
    q = select(Receipt).where(Receipt.trip_id == trip_id).order_by(Receipt.seq)
    if up_to_seq is not None:
        q = q.where(Receipt.seq <= up_to_seq)
    problems = []
    prev = genesis_hash(trip_id)
    expected_seq = 1
    for r in session.scalars(q):
        if r.seq != expected_seq:
            problems.append(f"receipt #{expected_seq} is missing (next found is #{r.seq})")
            expected_seq = r.seq
        if r.prev_hash != prev:
            problems.append(f"receipt #{r.seq} ({r.id}) does not link to the receipt before it")
        if not _self_ok(r):
            problems.append(f"receipt #{r.seq} ({r.id}) was altered: its contents no longer "
                            "match its hash")
        prev = r.hash
        expected_seq += 1
    return problems


def verify(session: Session, receipt_id: str) -> dict[str, Any]:
    r = _get(session, receipt_id)
    p = r.payload or {}
    checks: list[dict[str, Any]] = []

    def check(name: str, passed: bool, ok_text: str, bad_text: str) -> None:
        checks.append({"check": name, "passed": passed, "detail": ok_text if passed else bad_text})

    check("hash", _self_ok(r),
          "The receipt's contents still produce its stored hash.",
          "The receipt's contents do not match its hash: it was changed after it was issued.")

    problems = chain_problems(session, r.trip_id, r.seq)
    check("chain", not problems,
          f"All {r.seq} receipt(s) of this trip up to this one link correctly from the start.",
          "The chain is broken: " + "; ".join(problems) + ".")

    listed = {e["id"]: e for e in p.get("ledger", [])}
    actual = {e["id"]: e for e in ledger_snapshot(session, r.id)}
    ledger_ok = listed == actual
    check("ledger", ledger_ok,
          f"The {len(actual)} ledger entr{'y' if len(actual) == 1 else 'ies'} on this receipt "
          "match the database.",
          "The ledger in the database differs from what this receipt recorded "
          f"(receipt lists {sorted(listed)}, database has {sorted(actual)}"
          + ("" if set(listed) != set(actual) else "; amounts or types differ") + ").")

    if p.get("booking"):
        rec_b = p["booking"]
        exists = session.get(Booking, rec_b["id"]) is not None
        if exists:
            live = booking_snapshot(session, rec_b["id"])
            same = (live["total_paise"] == rec_b["total_paise"]
                    and live["lines"] == rec_b["lines"] and live["quote_id"] == rec_b["quote_id"])
        else:
            same = False
        check("booking", same,
              "The booking's price and lines in the database match this receipt.",
              "The booking in the database no longer matches this receipt (price, lines or quote "
              "differ, or it is missing).")

    valid = all(c["passed"] for c in checks)
    failed = [c["detail"] for c in checks if not c["passed"]]
    return {
        "ok": True,
        "valid": valid,
        "receipt_id": r.id,
        "trip": redact_trip_id(r.trip_id),
        "trip_note": ("The trip id is shortened on purpose: a receipt never gives access to "
                      "its trip. Verification still uses the full chain on the server."),
        "seq": r.seq,
        "action": r.action,
        "issued_at": ist(datetime.fromisoformat(p["issued_at"])) if p.get("issued_at") else None,
        "hash": r.hash,
        "summary": (
            f"Receipt #{r.seq} is genuine: it matches its hash, the chain and the database."
            if valid else "This receipt does NOT check out. " + " ".join(failed)
        ),
        "checks": checks,
        "verified_at": ist(db_now(session)),
    }
