"""D51: confirmation emails. Consent, atomic enqueue, honest status, caps, no secrets.

No network: EMAIL_MODE=log, or a fake Brevo transport.
"""

from __future__ import annotations

import logging

import pytest
from mcp import Client
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from receipts.domain import mailer
from receipts.models import EmailOutbox, TripContact


async def _call(name: str, args: dict) -> dict:
    from receipts.server import mcp

    async with Client(mcp) as client:
        return (await client.call_tool(name, args)).structured_content


async def _trip_and_quote() -> tuple[str, str]:
    trip = (await _call("create_trip", {"budget_rupees": 200000}))["trip_id"]
    s = await _call("search_flights", {"origin": "DEL", "destination": "BOM",
                                       "date": "2027-02-11"})
    return trip, s["results"][0]["quote_id"]


async def _book(trip: str, qid: str) -> dict:
    one = await _call("book_item", {"trip_id": trip, "quote_id": qid})
    return await _call("book_item", {"trip_id": trip, "quote_id": qid,
                                     "confirmation_id": one["confirmation_id"]})


def _rows(engine, trip: str) -> list[EmailOutbox]:
    with Session(engine) as s:
        return list(s.scalars(select(EmailOutbox).where(EmailOutbox.trip_id == trip)))


def test_mask_and_validation():
    assert mailer.mask("rigveda@gmail.com") == "r***@gmail.com"
    for bad in ("", "nope", "a@b", "a@@b.com", "x" * 250 + "@a.com", "a..b@c.com"):
        with pytest.raises(Exception):
            mailer._clean(bad)


async def test_off_by_default_reports_disabled(seeded, monkeypatch):
    monkeypatch.delenv("EMAIL_MODE", raising=False)
    trip, qid = await _trip_and_quote()
    try:
        out = await _book(trip, qid)
        assert out["ok"] and out["email"]["status"] == "disabled"
        assert _rows(seeded, trip) == []
    finally:
        await _call("reset_demo_data", {"trip_id": trip})


async def test_log_mode_full_flow(seeded, monkeypatch, caplog):
    monkeypatch.setenv("EMAIL_MODE", "log")
    trip, qid = await _trip_and_quote()
    try:
        # No address yet: honest not_set, nothing queued.
        out = await _book(trip, qid)
        assert out["email"]["status"] == "not_set" and _rows(seeded, trip) == []

        saved = await _call("set_contact_email", {"trip_id": trip, "email": "rigveda@example.com",
                                                  "consent": True})
        assert saved["ok"] and saved["email"] == "r***@example.com"
        assert "rigveda@example.com" not in str(saved)

        s = await _call("search_activities", {"city": "Mumbai", "date": "2027-02-12"})
        out = await _book(trip, s["results"][0]["quote_id"])
        assert out["email"]["status"] == "queued" and out["email"]["to"] == "r***@example.com"
        assert "Email" in out["summary"]
        rows = _rows(seeded, trip)
        assert len(rows) == 1 and rows[0].status == "queued"

        # A retry of the same booking queues nothing new.
        again = await _call("book_item", {"trip_id": trip, "quote_id": s["results"][0]["quote_id"],
                                          "confirmation_id": "cf_whatever"})
        assert len(_rows(seeded, trip)) == 1

        with caplog.at_level(logging.INFO, logger="receipts.email"):
            assert mailer.process_once(seeded) >= 1
        assert _rows(seeded, trip)[0].status == "logged"
        assert "rigveda@example.com" not in caplog.text and "r***@example.com" in caplog.text

        summ = await _call("get_trip_summary", {"trip_id": trip})
        assert summ["emails"][0]["status"] == "logged"
        assert summ["emails"][0]["to"] == "r***@example.com"
    finally:
        await _call("reset_demo_data", {"trip_id": trip})
    with Session(seeded) as s:  # reset forgets the address and the queued rows
        assert s.get(TripContact, trip) is None
        assert s.scalar(select(func.count()).select_from(EmailOutbox)
                        .where(EmailOutbox.trip_id == trip)) == 0


async def test_failed_booking_queues_no_email(seeded, monkeypatch):
    monkeypatch.setenv("EMAIL_MODE", "log")
    trip, _ = await _trip_and_quote()
    try:
        await _call("set_contact_email", {"trip_id": trip, "email": "a@example.com"})
        out = await _call("book_item", {"trip_id": trip, "quote_id": "q_doesnotexist",
                                        "confirmation_id": "cf_nope"})
        assert out["ok"] is False
        assert _rows(seeded, trip) == []
    finally:
        await _call("reset_demo_data", {"trip_id": trip})


async def test_consent_false_removes_and_address_cap(seeded, monkeypatch):
    monkeypatch.setenv("EMAIL_MODE", "log")
    trip, _ = await _trip_and_quote()
    try:
        for e in ("a@example.com", "b@example.com", "c@example.com"):
            assert (await _call("set_contact_email", {"trip_id": trip, "email": e}))["ok"]
        fourth = await _call("set_contact_email", {"trip_id": trip, "email": "d@example.com"})
        assert fourth["ok"] is False and "limit" in fourth["error"]
        gone = await _call("set_contact_email", {"trip_id": trip, "consent": False})
        assert gone["ok"] and gone["email"] is None
        with Session(seeded) as s:
            assert s.get(TripContact, trip) is None
    finally:
        await _call("reset_demo_data", {"trip_id": trip})


async def test_brevo_success_failure_and_no_key_leak(seeded, monkeypatch, caplog):
    monkeypatch.setenv("EMAIL_MODE", "brevo")
    monkeypatch.setenv("BREVO_API_KEY", "xkeysib-SECRET")
    monkeypatch.setenv("EMAIL_FROM", "sender@example.com")
    sent: list[dict] = []

    class Resp:
        def __init__(self, code, body):
            self.status_code, self._body = code, body

        def json(self):
            return self._body

    def fake_post(url, *, timeout, headers, json):
        assert url == mailer.BREVO_URL and headers["api-key"] == "xkeysib-SECRET"
        assert "SIMULATED BOOKING" in json["textContent"]
        sent.append(json)
        return Resp(201, {"messageId": "<m1@brevo>"}) if len(sent) == 1 else \
            Resp(401, {"code": "unauthorized", "message": "Key not found xkeysib-SECRET"})

    import httpx
    monkeypatch.setattr(httpx, "post", fake_post)
    trip, qid = await _trip_and_quote()
    try:
        await _call("set_contact_email", {"trip_id": trip, "email": "r@example.com"})
        out = await _book(trip, qid)
        assert out["email"]["status"] == "queued"
        with caplog.at_level(logging.INFO):
            mailer.process_once(seeded)
        row = _rows(seeded, trip)[0]
        assert row.status == "sent" and row.provider_message_id == "<m1@brevo>"
        summ = await _call("get_trip_summary", {"trip_id": trip})
        assert summ["emails"][0]["status"] == "sent"

        s = await _call("search_activities", {"city": "Mumbai", "date": "2027-02-12"})
        await _book(trip, s["results"][0]["quote_id"])
        for _ in range(mailer.MAX_ATTEMPTS):
            with Session(seeded) as s2:  # make the retry due now
                s2.execute(EmailOutbox.__table__.update()
                           .where(EmailOutbox.trip_id == trip, EmailOutbox.status == "queued")
                           .values(next_attempt_at=func.now() - func.make_interval(0, 0, 0, 0, 1)))
                s2.commit()
            mailer.process_once(seeded)
        failed = [r for r in _rows(seeded, trip) if r.template == "book" and r.status != "sent"]
        assert failed and failed[0].status == "failed"
        assert "SECRET" not in (failed[0].last_error or "") and "401" in failed[0].last_error
        assert "SECRET" not in caplog.text
    finally:
        await _call("reset_demo_data", {"trip_id": trip})


async def test_per_trip_cap_marks_skipped(seeded, monkeypatch):
    monkeypatch.setenv("EMAIL_MODE", "log")
    monkeypatch.setattr(mailer, "MAX_EMAILS_PER_TRIP", 1)
    trip, qid = await _trip_and_quote()
    try:
        await _call("set_contact_email", {"trip_id": trip, "email": "cap@example.com"})
        assert (await _book(trip, qid))["email"]["status"] == "queued"
        s = await _call("search_activities", {"city": "Mumbai", "date": "2027-02-12"})
        out = await _book(trip, s["results"][0]["quote_id"])
        assert out["ok"] and out["email"]["status"] == "skipped"
        assert "this trip reached 1 emails" in out["email"]["status_text"]
    finally:
        await _call("reset_demo_data", {"trip_id": trip})
