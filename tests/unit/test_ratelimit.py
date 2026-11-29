"""D27: limits are generous, plain-worded, self-clearing, and can be switched off."""

from __future__ import annotations

import pytest

from receipts import ratelimit
from receipts.errors import DomainError


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_writes_per_trip_limit_then_recovers(monkeypatch):
    monkeypatch.setenv("RATE_LIMITS", "on")
    clock = Clock()
    lim = ratelimit.Limiter(clock)
    for _ in range(60):
        ratelimit.check(trip_id="trp_x", write=True, limiter=lim)
    with pytest.raises(DomainError) as e:
        ratelimit.check(trip_id="trp_x", write=True, limiter=lim)
    msg = e.value.message
    assert "Too many changes to this trip" in msg and "60 per minute" in msg
    assert "Nothing was changed" in msg and len(e.value.alternatives) == 2
    other = "trp_y"  # another trip is unaffected
    ratelimit.check(trip_id=other, write=True, limiter=lim)
    clock.t += 2  # one token back after a second
    ratelimit.check(trip_id="trp_x", write=True, limiter=lim)


def test_reads_are_not_counted_as_writes(monkeypatch):
    monkeypatch.setenv("RATE_LIMITS", "on")
    lim = ratelimit.Limiter(Clock())
    for _ in range(250):
        ratelimit.check(trip_id="trp_x", limiter=lim)


def test_create_trip_per_address(monkeypatch):
    monkeypatch.setenv("RATE_LIMITS", "on")
    lim = ratelimit.Limiter(Clock())
    token = ratelimit.client_ip.set("203.0.113.7")
    try:
        for _ in range(1000):
            ratelimit.check(create=True, limiter=lim)
        with pytest.raises(DomainError, match="new trips from one address"):
            ratelimit.check(create=True, limiter=lim)
        ratelimit.client_ip.set("198.51.100.2")  # a different caller is fine
        ratelimit.check(create=True, limiter=lim)
    finally:
        ratelimit.client_ip.reset(token)


def test_switch_off(monkeypatch):
    monkeypatch.setenv("RATE_LIMITS", "off")
    lim = ratelimit.Limiter(Clock())
    for _ in range(500):
        ratelimit.check(trip_id="trp_x", write=True, limiter=lim)


def test_limits_are_far_above_human_pace():
    """A chat makes about 1-2 calls a second; every per-minute limit allows 60+, and a judge
    would never create 1,000 trips in an hour."""
    for name, (allowed, per, _) in ratelimit.LIMITS.items():
        if per == 60:
            assert allowed >= 60, name
    # Connectors share provider addresses, so this one bucket covers many judges.
    assert ratelimit.LIMITS["create_ip"][:2] == (1000, 3600)


async def test_middleware_sets_client_ip():
    seen = {}

    async def app(scope, receive, send):
        seen["ip"] = ratelimit.client_ip.get()

    await ratelimit.ClientIPMiddleware(app)({"type": "http", "client": ("192.0.2.9", 1234)},
                                            None, None)
    assert seen["ip"] == "192.0.2.9"
    assert ratelimit.client_ip.get() == "unknown"
