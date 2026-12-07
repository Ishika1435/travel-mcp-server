"""Generous in-memory rate limits (D27). Far above anything a person in a chat can reach.

Hitting a limit is a plain tool result (ok: false, "wait N seconds"), never an HTTP error,
and it clears by itself. No IP is ever banned. RATE_LIMITS=off disables everything.
"""

from __future__ import annotations

import contextvars
import math
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from receipts.errors import DomainError

client_ip: contextvars.ContextVar[str] = contextvars.ContextVar("client_ip", default="unknown")

# name: (allowed, per seconds, plain description)
LIMITS: dict[str, tuple[int, int, str]] = {
    "trip": (300, 60, "calls for this trip"),
    "trip_write": (60, 60, "changes to this trip"),
    "create_ip": (1000, 3600, "new trips from one address"),
    "ip": (3000, 60, "calls from one address"),
    "contact_ip": (20, 3600, "email address changes from one address"),  # D51
}


@dataclass
class _Bucket:
    tokens: float
    updated: float


class Limiter:
    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._buckets: dict[tuple[str, str], _Bucket] = {}
        self._lock = threading.Lock()

    def take(self, name: str, key: str) -> float:
        """Take one token; return 0 if allowed, else seconds until the next token."""
        allowed, per, _ = LIMITS[name]
        rate = allowed / per
        now = self._clock()
        with self._lock:
            b = self._buckets.get((name, key))
            if b is None:
                b = self._buckets[(name, key)] = _Bucket(float(allowed), now)
            b.tokens = min(float(allowed), b.tokens + (now - b.updated) * rate)
            b.updated = now
            if b.tokens >= 1:
                b.tokens -= 1
                return 0.0
            wait = (1 - b.tokens) / rate
            if len(self._buckets) > 20000:
                self._prune(now)
            return wait

    def _prune(self, now: float) -> None:
        full = [k for k, b in self._buckets.items()
                if b.tokens + (now - b.updated) * LIMITS[k[0]][0] / LIMITS[k[0]][1] >= LIMITS[k[0]][0]]
        for k in full:
            del self._buckets[k]


_limiter = Limiter()


def enabled() -> bool:
    return os.environ.get("RATE_LIMITS", "on").strip().lower() not in ("off", "0", "false", "no")


def check(*, trip_id: str | None = None, write: bool = False, create: bool = False,
          contact: bool = False, limiter: Limiter | None = None) -> None:
    if not enabled():
        return
    lim = limiter or _limiter
    ip = client_ip.get()
    keys: list[tuple[str, str]] = [("ip", ip)]
    if create:
        keys.append(("create_ip", ip))
    if contact:
        keys.append(("contact_ip", ip))
    if trip_id:
        keys.append(("trip", trip_id.strip()))
        if write:
            keys.append(("trip_write", trip_id.strip()))
    for name, key in keys:
        wait = lim.take(name, key)
        if wait > 0:
            allowed, per, what = LIMITS[name]
            seconds = max(1, math.ceil(wait))
            window = "minute" if per == 60 else "hour"
            raise DomainError(
                f"Too many {what} in a short time (the limit is {allowed} per {window}). "
                f"Wait {seconds} second(s) and try again. Nothing was changed.",
                [f"Wait {seconds} second(s), then repeat the same call",
                 "Make one call at a time rather than many in a loop"],
            )


class ClientIPMiddleware:
    """Pure ASGI middleware: remember the caller's address for this request.

    uvicorn runs with --proxy-headers, so scope['client'] is the real client behind
    Render's proxy.
    """

    def __init__(self, app: Any):
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") == "http":
            client = scope.get("client")
            token = client_ip.set(client[0] if client else "unknown")
            try:
                await self.app(scope, receive, send)
            finally:
                client_ip.reset(token)
            return
        await self.app(scope, receive, send)
