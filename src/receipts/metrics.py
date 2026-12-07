"""Per-call measurements (D48): wall time, SQL statements and reply size for every tool.

safe_tool opens a measurement around each tool call; the engine listener counts every
statement the call sends to Postgres. Nothing here logs arguments, ids or emails.
"""

from __future__ import annotations

import contextvars
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger("receipts.metrics")


@dataclass
class Measure:
    started: float = field(default_factory=time.perf_counter)
    queries: int = 0

    def ms(self) -> int:
        return int((time.perf_counter() - self.started) * 1000)


current: contextvars.ContextVar[Measure | None] = contextvars.ContextVar("measure", default=None)


def count_query(*_: Any, **__: Any) -> None:
    """SQLAlchemy before_cursor_execute listener."""
    m = current.get()
    if m is not None:
        m.queries += 1


def attach(engine: Any) -> None:
    from sqlalchemy import event

    if not event.contains(engine, "before_cursor_execute", count_query):
        event.listen(engine, "before_cursor_execute", count_query)


def record(tool: str, m: Measure, out: Any) -> int:
    """Stamp server_ms on a successful dict reply and log one line per call (errors are
    logged with their time but keep their plain {ok, error, alternatives} shape)."""
    ms = m.ms()
    if isinstance(out, dict):
        if out.get("ok") is not False:
            # Right after "ok": D2 keeps changed, trip_total, remaining_budget as the last keys.
            items = [(k, v) for k, v in out.items() if k != "server_ms"]
            out.clear()
            out.update(items[:1])
            out["server_ms"] = ms
            out.update(items[1:])
        try:
            size = len(json.dumps(out, ensure_ascii=False, default=str).encode())
        except (TypeError, ValueError):
            size = -1
        ok = out.get("ok")
    else:
        size, ok = -1, None
    log.info("tool=%s ok=%s server_ms=%d queries=%d reply_bytes=%d", tool, ok, ms, m.queries, size)
    return ms
