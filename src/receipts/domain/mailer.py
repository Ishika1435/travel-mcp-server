"""Booking confirmation emails (D51): consented, queued atomically, sent after commit.

- An address is stored only through set_contact_email with consent, in trip_contacts: never
  in a receipt, the trip's preferences or a log line. Replies show it masked (r***@gmail.com).
- A non-duplicate book, change or cancel inserts one email_outbox row in the SAME transaction
  as the booking: commit means queued, rollback means no email. UNIQUE(receipt_id, template)
  makes retries harmless.
- A worker thread claims queued rows (FOR UPDATE SKIP LOCKED) and delivers them after commit.
  A failed email never touches the booking.
- EMAIL_MODE: off (default; nothing is queued), log (test mode: logged, never sent), brevo
  (POST to the Brevo transactional API). "sent" is reported only after Brevo answers 2xx.
- Content is built from the receipt's own payload: no user-written text (trip label, notes),
  so the endpoint can't be used to send arbitrary messages. Every email says SIMULATED.
- Caps: 3 addresses per trip, 10 emails per trip, 5 per recipient per day, EMAIL_DAILY_CAP in
  all; set_contact_email is also rate limited per IP.
"""

from __future__ import annotations

import hashlib
import html
import logging
import os
import re
import threading
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from receipts.config import receipt_page_url
from receipts.errors import DomainError
from receipts.models import EmailOutbox, Receipt, TripContact

log = logging.getLogger("receipts.email")

CONSENT_VERSION = "c1-2026-12-07"
MAX_ADDRESSES_PER_TRIP = 3
MAX_EMAILS_PER_TRIP = 10
MAX_PER_RECIPIENT_PER_DAY = 5
MAX_ATTEMPTS = 3
BREVO_URL = "https://api.brevo.com/v3/smtp/email"
TEMPLATES = {"book": "Booking confirmed", "change": "Booking changed", "cancel": "Booking cancelled"}
_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9.\-]{1,185}\.[A-Za-z]{2,24}$")

wake = threading.Event()


def mode() -> str:
    m = os.environ.get("EMAIL_MODE", "off").strip().lower()
    return m if m in ("off", "log", "brevo") else "off"


def daily_cap() -> int:
    try:
        return max(0, int(os.environ.get("EMAIL_DAILY_CAP", "200")))
    except ValueError:
        return 200


def mask(email: str) -> str:
    """'rigveda@gmail.com' -> 'r***@gmail.com'."""
    local, _, domain = email.partition("@")
    return f"{local[:1]}***@{domain}"


def email_hash(email: str) -> str:
    return hashlib.sha256(email.strip().lower().encode()).hexdigest()


def _clean(raw: str) -> str:
    e = (raw or "").strip()
    if len(e) > 254 or not _EMAIL_RE.match(e) or ".." in e:
        raise DomainError(
            "That doesn't look like an email address.",
            ["Ask the user to type their email address again, e.g. name@example.com"])
    return e


# --- consent ---------------------------------------------------------------------------


def set_contact(session: Session, *, trip_id: str, email: str | None, consent: bool,
                now: datetime) -> dict[str, Any]:
    from receipts.domain import trips

    t = trips.get(session, trip_id)
    current = session.get(TripContact, t.id)
    if not consent:
        if current is not None:
            session.delete(current)
            session.execute(update(EmailOutbox)
                            .where(EmailOutbox.trip_id == t.id, EmailOutbox.status == "queued")
                            .values(status="skipped", last_error="consent withdrawn"))
        return {"ok": True, "email": None, "consent": False,
                "message": "Email removed. No more confirmation emails for this trip.",
                "summary": "Email removed: no confirmation emails will be sent for this trip."}
    if not email:
        raise DomainError("Give the email address to send confirmations to.",
                          ["Ask the user for their email address"])
    e = _clean(email)
    h = email_hash(e)
    used = 1
    if current is not None:
        used = current.addresses_used + (0 if current.email_hash == h else 1)
        if used > MAX_ADDRESSES_PER_TRIP:
            raise DomainError(
                f"This trip has already used {MAX_ADDRESSES_PER_TRIP} email addresses, the limit.",
                [f"Keep sending to {mask(current.email)}",
                 "Withdraw consent with consent=false to stop emails"])
        current.email, current.email_hash, current.consent_at = e, h, now
        current.consent_version, current.addresses_used = CONSENT_VERSION, used
    else:
        session.add(TripContact(trip_id=t.id, email=e, email_hash=h, consent_at=now,
                                consent_version=CONSENT_VERSION, addresses_used=1))
    session.flush()
    state = {"off": "Email is turned off on this server, so nothing will be sent for now.",
             "log": "This server is in email test mode: confirmations are logged, not sent.",
             "brevo": "Confirmations will be emailed after each booking, change or cancellation."}
    msg = f"Saved {mask(e)} for this trip's confirmation emails. {state[mode()]}"
    return {"ok": True, "email": mask(e), "consent": True, "email_mode": mode(),
            "message": msg, "summary": msg}


def remove_for_trip(session: Session, trip_id: str) -> None:
    """Reset: forget the address and stop anything still queued."""
    session.execute(delete(TripContact).where(TripContact.trip_id == trip_id))
    session.execute(update(EmailOutbox)
                    .where(EmailOutbox.trip_id == trip_id, EmailOutbox.status == "queued")
                    .values(status="skipped", last_error="trip reset"))


# --- enqueue (inside the booking transaction) -----------------------------------------


STATUS_TEXT = {
    "queued": "Confirmation email queued to {to}.",
    "sending": "Confirmation email to {to} is being sent.",
    "sent": "Confirmation email sent to {to}.",
    "logged": "Test mode: the confirmation email to {to} was logged on the server, not sent.",
    "failed": "The confirmation email to {to} could not be sent; the booking is not affected.",
    "skipped": "No confirmation email was sent to {to}: {why}.",
    "not_set": "No email on file. If the user wants confirmations, ask for their email and "
               "consent, then call set_contact_email.",
    "disabled": "Email confirmations are turned off on this server.",
}


def _status(status: str, to: str | None = None, why: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"status": status,
                           "status_text": STATUS_TEXT[status].format(to=to, why=why or "a limit")}
    if to:
        out["to"] = to
    return out


def enqueue(session: Session, *, trip_id: str, receipt_id: str, template: str,
            now: datetime) -> dict[str, Any]:
    """Queue one confirmation for a new receipt. Call inside the booking's transaction."""
    if mode() == "off":
        return _status("disabled")
    # The receipt's own trip id, not the caller's spelling of it.
    trip_id = session.scalar(select(Receipt.trip_id).where(Receipt.id == receipt_id)) or trip_id
    contact = session.get(TripContact, trip_id)
    if contact is None:
        return _status("not_set")
    to = mask(contact.email)
    day_ago = now - timedelta(days=1)
    limit = None
    if session.scalar(select(func.count()).select_from(EmailOutbox)
                      .where(EmailOutbox.trip_id == trip_id)) >= MAX_EMAILS_PER_TRIP:
        limit = f"this trip reached {MAX_EMAILS_PER_TRIP} emails"
    elif session.scalar(select(func.count()).select_from(EmailOutbox)
                        .where(EmailOutbox.email_hash == contact.email_hash,
                               EmailOutbox.created_at > day_ago,
                               EmailOutbox.status != "skipped")) >= MAX_PER_RECIPIENT_PER_DAY:
        limit = f"at most {MAX_PER_RECIPIENT_PER_DAY} emails a day go to one address"
    elif session.scalar(select(func.count()).select_from(EmailOutbox)
                        .where(EmailOutbox.created_at > day_ago,
                               EmailOutbox.status != "skipped")) >= daily_cap():
        limit = "the server's daily email limit was reached"
    status = "skipped" if limit else "queued"
    session.execute(pg_insert(EmailOutbox).values(
        trip_id=trip_id, receipt_id=receipt_id, template=template, to_email=contact.email,
        email_hash=contact.email_hash, status=status, last_error=limit,
    ).on_conflict_do_nothing(index_elements=["receipt_id", "template"]))
    return _status(status, to, limit)


MAX_RESENDS_PER_RECEIPT = 2
RESEND_COOLDOWN_SECONDS = 120


def resend(session: Session, *, trip_id: str, receipt_id: str, now: datetime) -> dict[str, Any]:
    """Queue a fresh copy of a booking, change or cancellation email (D57). Only to the
    trip's current consented address; never while one for this receipt is still on its way;
    at most MAX_RESENDS_PER_RECEIPT per receipt, RESEND_COOLDOWN_SECONDS apart, and inside
    every enqueue cap. Writes no receipt: an email is not a ledger event."""
    from receipts.domain import trips

    t = trips.lock(session, trip_id)  # one resend at a time per trip
    rid = (receipt_id or "").strip()
    r = session.get(Receipt, rid) if rid else None
    if r is None or r.trip_id != t.id:
        raise DomainError(f"I can't find receipt '{rid}' on this trip.",
                          ["Call get_trip_summary: each booked item shows its receipt_id"])
    if r.action not in TEMPLATES:
        raise DomainError(
            f"Receipt {r.id} records a {r.action}, which has no confirmation email. Only "
            "booking, change and cancellation receipts do.",
            ["Call get_trip_summary and pick the receipt_id of a booked item"])
    if mode() == "off":
        st = _status("disabled")
        return {"ok": True, "resent": False, "receipt_id": r.id, "email": st,
                "message": st["status_text"], "summary": st["status_text"]}
    contact = session.get(TripContact, t.id)
    if contact is None:
        raise DomainError("There is no email address on file for this trip, so nothing can be "
                          "resent.",
                          ["Ask the user for their email and consent, call set_contact_email, "
                           "then resend_confirmation again"])
    to = mask(contact.email)
    rows = session.scalars(select(EmailOutbox).where(EmailOutbox.receipt_id == r.id)
                           .order_by(EmailOutbox.id)).all()
    pending = [x for x in rows if x.status in ("queued", "sending")]
    if pending:
        st = _status(pending[-1].status, mask(pending[-1].to_email))
        msg = ("An email for this receipt is already on its way, so no second copy was "
               "queued. " + st["status_text"])
        return {"ok": True, "resent": False, "receipt_id": r.id, "email": st,
                "message": msg, "summary": msg}
    resends = [x for x in rows if x.template.startswith("resend")]
    if len(resends) >= MAX_RESENDS_PER_RECEIPT:
        raise DomainError(
            f"This confirmation was already resent {MAX_RESENDS_PER_RECEIPT} times, the limit.",
            ["Open the receipt page instead: it always shows the booking",
             "Ask the user to check their spam folder"])
    db_now = session.scalar(select(func.now()))
    last = max((x.created_at for x in rows), default=None)
    if last is not None and (db_now - last).total_seconds() < RESEND_COOLDOWN_SECONDS:
        wait = int(RESEND_COOLDOWN_SECONDS - (db_now - last).total_seconds()) + 1
        raise DomainError(f"An email for this receipt was queued moments ago. Try again in "
                          f"{wait} seconds.",
                          ["Ask the user to check their inbox and spam folder first"])
    st = enqueue(session, trip_id=t.id, receipt_id=r.id,
                 template=f"resend{len(resends) + 1}", now=now)
    queued = st["status"] == "queued"
    msg = (f"A copy of the {TEMPLATES[r.action].lower()} email is queued to {to}."
           if queued else st["status_text"])
    return {"ok": True, "resent": queued, "receipt_id": r.id, "email": st,
            "resends_left": MAX_RESENDS_PER_RECEIPT - len(resends) - (1 if queued else 0),
            "message": msg, "summary": msg}


def enqueue_status_without_row() -> dict[str, Any]:
    """The state to report when a receipt has no outbox row (email off, or no address)."""
    return _status("disabled") if mode() == "off" else _status("not_set")


def status_for(session: Session, receipt_id: str) -> dict[str, Any] | None:
    """The email state of one receipt, for replies to retries and the trip summary."""
    row = session.scalar(select(EmailOutbox).where(EmailOutbox.receipt_id == receipt_id)
                         .order_by(EmailOutbox.id).limit(1))
    if row is None:
        return None
    return _status(row.status, mask(row.to_email), row.last_error)


def trip_emails(session: Session, trip_id: str) -> list[dict[str, Any]]:
    rows = session.scalars(select(EmailOutbox).where(EmailOutbox.trip_id == trip_id)
                           .order_by(EmailOutbox.id)).all()
    return [{"receipt_id": r.receipt_id, "template": r.template, "to": mask(r.to_email),
             "status": r.status} for r in rows]


# --- content ---------------------------------------------------------------------------


def render(session: Session, row: EmailOutbox) -> tuple[str, str, str]:
    """Subject, plain text and HTML, from the receipt payload only (no user-written text)."""
    from receipts.domain.booking import booking_view
    from receipts.domain.formatting import inr, redact_trip_id

    r = session.get(Receipt, row.receipt_id)
    p = r.payload
    b = booking_view(p["booking"])
    tot = p.get("totals") or {}
    resent = row.template.startswith("resend")
    title = TEMPLATES.get(r.action if resent else row.template, "Booking update") + \
        (" (copy)" if resent else "")
    lines = [
        "SIMULATED BOOKING - sample data. No real reservation was made and no payment was taken.",
        "",
        f"{title}: {b['what']}",
        f"When: {b['starts']} to {b['ends']}",
        f"Price: {b['price']} · Status: {b['status']}",
    ]
    if p.get("refund_paise"):
        lines.append(f"Refund: {inr(p['refund_paise'])}")
    if tot:
        net = tot.get("net_paise", tot.get("spent_paise", 0) - tot.get("refunded_paise", 0))
        lines.append(f"Trip total: {inr(net)} of a {inr(tot.get('budget_paise', 0))} budget")
    lines += [
        f"Booking: {b['booking_id']} · Trip: {redact_trip_id(r.trip_id)}",
        f"Receipt #{r.seq}: {receipt_page_url(r.id)}",
        "The receipt is chained by hash to the trip's earlier receipts; anyone can check it "
        "with verify_receipt.",
        "",
        "Receipts, Not Promises - a SEED Hackathon 2026 demo.",
    ]
    text_body = "\n".join(lines)
    html_body = ("<div style=\"font-family:sans-serif;max-width:560px\">"
                 "<p style=\"background:#fff3cd;padding:8px;border-radius:4px\"><b>SIMULATED "
                 "BOOKING</b> - sample data. No real reservation was made and no payment was "
                 "taken.</p>"
                 + "".join(f"<p>{html.escape(l)}</p>" for l in lines[2:] if l)
                 + "</div>")
    subject = f"[Sample data] {title}: {b['what']}"[:150]
    return subject, text_body, html_body


# --- delivery --------------------------------------------------------------------------


def _send_brevo(to: str, subject: str, text_body: str, html_body: str) -> tuple[bool, str]:
    """Returns (ok, message id or a short error). Never logs or returns the API key."""
    import httpx

    key = os.environ.get("BREVO_API_KEY", "")
    sender = os.environ.get("EMAIL_FROM", "")
    if not key or not sender:
        return False, "BREVO_API_KEY or EMAIL_FROM is not set"
    try:
        resp = httpx.post(BREVO_URL, timeout=5.0, headers={
            "api-key": key, "accept": "application/json", "content-type": "application/json"},
            json={"sender": {"email": sender,
                             "name": os.environ.get("EMAIL_FROM_NAME", "Receipts, Not Promises")},
                  "to": [{"email": to}], "subject": subject,
                  "textContent": text_body, "htmlContent": html_body})
    except httpx.HTTPError as e:
        return False, f"network error: {type(e).__name__}"
    if 200 <= resp.status_code < 300:
        try:
            return True, str(resp.json().get("messageId", ""))[:120]
        except ValueError:
            return True, ""
    reason = ""
    try:
        reason = str(resp.json().get("code", ""))[:40]
    except ValueError:
        pass
    return False, f"HTTP {resp.status_code} {reason}".strip()


def _claim(engine: Any, limit: int = 5) -> list[int]:
    with Session(engine) as s:
        # A row stuck in 'sending' (a crash mid-send) goes back to the queue after 5 minutes.
        s.execute(update(EmailOutbox)
                  .where(EmailOutbox.status == "sending",
                         EmailOutbox.next_attempt_at < func.now() - text("interval '5 minutes'"))
                  .values(status="queued"))
        ids = list(s.scalars(
            select(EmailOutbox.id)
            .where(EmailOutbox.status == "queued", EmailOutbox.next_attempt_at <= func.now())
            .order_by(EmailOutbox.id).limit(limit).with_for_update(skip_locked=True)))
        if ids:
            s.execute(update(EmailOutbox).where(EmailOutbox.id.in_(ids))
                      .values(status="sending", attempts=EmailOutbox.attempts + 1,
                              next_attempt_at=func.now()))
        s.commit()
    return ids


def process_once(engine: Any) -> int:
    """Deliver what is queued now. Returns how many rows it handled."""
    handled = 0
    for oid in _claim(engine):
        with Session(engine) as s:
            row = s.get(EmailOutbox, oid)
            if row is None:
                continue
            try:
                subject, text_body, html_body = render(s, row)
            except Exception as e:  # noqa: BLE001 - a broken render fails the email, not the server
                row.status, row.last_error = "failed", f"render error: {type(e).__name__}"
                s.commit()
                handled += 1
                continue
            m = mode()
            if m == "log":
                log.info("email logged template=%s receipt=%s to=%s subject_chars=%d",
                         row.template, row.receipt_id, mask(row.to_email), len(subject))
                row.status, row.sent_at = "logged", func.now()
            elif m == "brevo":
                ok, info = _send_brevo(row.to_email, subject, text_body, html_body)
                if ok:
                    row.status, row.provider_message_id, row.sent_at = "sent", info, func.now()
                    log.info("email sent template=%s receipt=%s to=%s", row.template,
                             row.receipt_id, mask(row.to_email))
                elif row.attempts >= MAX_ATTEMPTS:
                    row.status, row.last_error = "failed", info[:200]
                    log.warning("email failed receipt=%s: %s", row.receipt_id, info)
                else:
                    row.status, row.last_error = "queued", info[:200]
                    row.next_attempt_at = func.now() + text(
                        f"interval '{30 * 2 ** row.attempts} seconds'")
            else:
                row.status, row.last_error = "skipped", "email is off"
            try:
                s.commit()
            except Exception:  # noqa: BLE001 - e.g. the trip was reset while sending
                s.rollback()
            handled += 1
    return handled


class Worker(threading.Thread):
    """Daemon thread: wakes when a booking commits (wake.set()) and every 30 seconds."""

    def __init__(self, engine: Any, interval: float = 30.0):
        super().__init__(name="email-worker", daemon=True)
        self.engine, self.interval = engine, interval
        self.stopping = threading.Event()

    def run(self) -> None:
        while not self.stopping.is_set():
            try:
                while process_once(self.engine):
                    pass
            except Exception:  # noqa: BLE001 - keep the worker alive; the next pass retries
                log.exception("email worker pass failed")
            wake.wait(self.interval)
            wake.clear()

    def stop(self) -> None:
        self.stopping.set()
        wake.set()
