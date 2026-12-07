"""Measure latency and payload size of an MCP endpoint (D48). Reports only what it measured.

    python scripts/bench.py --url http://localhost:8000/mcp --flow full --n 5
    python scripts/bench.py --url https://receipts-mcp.onrender.com/mcp --flow search --n 5

Flows:
  search  /health, initialize, tools/list, then the three searches n times. Writes nothing
          but short-lived quotes, so it is the only flow allowed against a Render URL.
  full    search, plus create_trip, book (two steps), get_trip_summary, preview_change,
          cancel_booking, get_receipt, verify_receipt, break_my_trip, find_repairs and
          reset_demo_data on throwaway trips that are reset at the end.

For each call it records the round trip seen by this client (rt_ms), the server's own
server_ms when the reply has one, and the size of the HTTP body and of the reply's text
content: the text is what an assistant reads, so its size drives model-side time.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
SEARCH_DAY = "2027-01-20"  # inside the original sample window, so old and new servers both answer


@dataclass
class Sample:
    rt_ms: float
    server_ms: int | None
    body_bytes: int
    text_bytes: int


@dataclass
class Bench:
    url: str
    client: httpx.Client
    samples: dict[str, list[Sample]] = field(default_factory=lambda: defaultdict(list))
    notes: list[str] = field(default_factory=list)
    _id: int = 0

    def rpc(self, method: str, params: dict | None = None, notify: bool = False) -> tuple[Any, float, int]:
        body: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            body["params"] = params
        if not notify:
            self._id += 1
            body["id"] = self._id
        t = time.perf_counter()
        r = self.client.post(self.url, json=body, headers=HEADERS)
        ms = (time.perf_counter() - t) * 1000
        if notify:
            return None, ms, len(r.content)
        r.raise_for_status()
        text = r.text
        if r.headers.get("content-type", "").startswith("text/event-stream"):
            text = next(line[5:] for line in text.splitlines() if line.startswith("data:"))
        return json.loads(text), ms, len(r.content)

    def call(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        res, ms, size = self.rpc("tools/call", {"name": tool, "arguments": args})
        result = res.get("result") or {}
        out = result.get("structuredContent") or {}
        if not out and result.get("content"):
            try:
                out = json.loads(result["content"][0].get("text", "{}"))
            except (ValueError, KeyError, IndexError):
                out = {}
        text_bytes = sum(len(c.get("text", "").encode()) for c in result.get("content", []))
        self.samples[tool].append(Sample(ms, out.get("server_ms"), size, text_bytes))
        return out


def pct(values: list[float], p: float) -> float:
    if not values:
        return float("nan")
    ordered = sorted(values)
    k = max(0, min(len(ordered) - 1, round(p / 100 * (len(ordered) - 1))))
    return ordered[k]


def handshake(b: Bench) -> dict[str, Any]:
    base = b.url.rsplit("/mcp", 1)[0]
    t = time.perf_counter()
    h = b.client.get(base + "/health")
    first_health = (time.perf_counter() - t) * 1000
    b.notes.append(f"First /health: {first_health:.0f} ms (HTTP {h.status_code}, {h.text.strip()}). "
                   "A cold Render instance shows here as tens of seconds.")
    for _ in range(3):
        t = time.perf_counter()
        b.client.get(base + "/health")
        b.samples["/health (warm)"].append(Sample((time.perf_counter() - t) * 1000, None, 0, 0))
    init, ms, size = b.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                          "clientInfo": {"name": "bench", "version": "0"}})
    b.samples["initialize"].append(Sample(ms, None, size, 0))
    b.rpc("notifications/initialized", notify=True)
    tools, ms, size = b.rpc("tools/list", {})
    b.samples["tools/list"].append(Sample(ms, None, size, 0))
    listed = tools["result"]["tools"]
    instructions = init["result"].get("instructions") or ""
    desc_chars = sum(len(t.get("description") or "") for t in listed)
    schema_bytes = len(json.dumps(listed, separators=(",", ":")).encode())
    return {
        "version": init["result"].get("serverInfo", {}).get("version"),
        "tools": len(listed),
        "instructions_chars": len(instructions),
        "description_chars": desc_chars,
        "tools_list_bytes": schema_bytes,
        "names": [t["name"] for t in listed],
    }


def search_round(b: Bench) -> None:
    b.call("search_flights", {"origin": "Delhi", "destination": "Mumbai", "date": SEARCH_DAY})
    b.call("search_stays", {"city": "Goa", "check_in": SEARCH_DAY, "check_out": "2027-01-22"})
    b.call("search_activities", {"city": "Jaipur", "date": SEARCH_DAY})


def full_round(b: Bench, trips: list[str]) -> None:
    created = b.call("create_trip", {"budget_rupees": 200000, "travellers": 1,
                                     "label": "bench (throwaway)"})
    if not created.get("ok"):
        b.notes.append(f"create_trip failed: {created.get('error')}")
        return
    trip = created["trip_id"]
    trips.append(trip)
    found = b.call("search_flights", {"origin": "Delhi", "destination": "Mumbai", "date": SEARCH_DAY})
    if not found.get("results"):
        b.notes.append("no flights to book in the full flow")
        return
    quote = found["results"][0]["quote_id"]
    step1 = b.call("book_item", {"trip_id": trip, "quote_id": quote})
    step2 = b.call("book_item", {"trip_id": trip, "quote_id": quote,
                                 "confirmation_id": step1.get("confirmation_id")})
    booking_id = (step2.get("booking") or {}).get("booking_id")
    receipt_id = (step2.get("receipt") or {}).get("receipt_id") or step2.get("receipt_id")
    b.call("get_trip_summary", {"trip_id": trip})
    if receipt_id:
        b.call("get_receipt", {"receipt_id": receipt_id})
        b.call("verify_receipt", {"receipt_id": receipt_id})
    if booking_id:
        b.call("break_my_trip", {"trip_id": trip, "booking_id": booking_id,
                                 "kind": "flight_cancelled"})
        b.call("find_repairs", {"trip_id": trip})
        pv = b.call("preview_change", {"trip_id": trip, "booking_id": booking_id,
                                       "action": "cancel"})
        if pv.get("preview_id"):
            b.call("cancel_booking", {"trip_id": trip, "preview_id": pv["preview_id"]})


def whole_trip_round(b: Bench, trips: list[str]) -> None:
    """D55: plan_trip, then book the first package with book_trip (two steps), the itinerary,
    and cancel_trip (two steps). Only on servers that have these tools."""
    plan = b.call("plan_trip", {"origin": "Delhi", "destination": "Dubai", "depart": SEARCH_DAY,
                                "return_date": "2027-01-23", "travellers": 2})
    pk = (plan.get("packages") or [{}])[0].get("quote_ids")
    created = b.call("create_trip", {"budget_rupees": 400000, "travellers": 2,
                                     "label": "bench whole trip (throwaway)"})
    if not pk or not created.get("ok"):
        b.notes.append("whole-trip round skipped: no package or trip")
        return
    trip = created["trip_id"]
    trips.append(trip)
    s1 = b.call("book_trip", {"trip_id": trip, "quote_ids": pk})
    if s1.get("confirmation_ids"):
        b.call("book_trip", {"trip_id": trip, "quote_ids": s1["quote_ids"],
                             "confirmation_ids": s1["confirmation_ids"]})
    b.call("get_itinerary", {"trip_id": trip})
    c1 = b.call("cancel_trip", {"trip_id": trip})
    if c1.get("preview_ids"):
        b.call("cancel_trip", {"trip_id": trip, "preview_ids": c1["preview_ids"]})


def report(b: Bench, meta: dict[str, Any], flow: str, n: int, label: str) -> str:
    when = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        f"### {label}",
        "",
        f"- Measured {when} against `{b.url}`, server version {meta['version']}, flow `{flow}`, "
        f"{n} round(s).",
        f"- Tools listed: {meta['tools']}. Server instructions: {meta['instructions_chars']:,} chars. "
        f"Tool descriptions: {meta['description_chars']:,} chars. Whole tools/list: "
        f"{meta['tools_list_bytes']:,} bytes (sent to the assistant's context every turn).",
        *[f"- {note}" for note in b.notes],
        "",
        "| Call | n | round trip p50 | round trip p95 | server_ms p50 | server_ms p95 "
        "| HTTP body p50 | reply text p50 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for name, ss in b.samples.items():
        rt = [s.rt_ms for s in ss]
        srv = [s.server_ms for s in ss if s.server_ms is not None]
        body = [s.body_bytes for s in ss]
        txt = [s.text_bytes for s in ss]
        srv_p50 = f"{pct(srv, 50):.0f} ms" if srv else "not reported"
        srv_p95 = f"{pct(srv, 95):.0f} ms" if srv else "not reported"
        lines.append(
            f"| `{name}` | {len(ss)} | {pct(rt, 50):.0f} ms | {pct(rt, 95):.0f} ms | {srv_p50} | "
            f"{srv_p95} | {statistics.median(body):,.0f} B | "
            f"{statistics.median(txt):,.0f} B |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", required=True, help="MCP endpoint, ending in /mcp")
    ap.add_argument("--flow", choices=["search", "full"], default="search")
    ap.add_argument("--n", type=int, default=5)
    ap.add_argument("--label", default="Benchmark")
    ap.add_argument("--out", help="Append the markdown report to this file (default: print only)")
    args = ap.parse_args(argv)

    if args.flow == "full" and "render.com" in args.url:
        print("Refusing the full flow against a Render URL: it books on the shared database. "
              "Use --flow search there.", file=sys.stderr)
        return 2

    trips: list[str] = []
    with httpx.Client(timeout=120) as client:
        b = Bench(args.url, client)
        meta = handshake(b)
        try:
            for _ in range(args.n):
                if args.flow == "full":
                    full_round(b, trips)
                    if "book_trip" in meta["names"]:
                        whole_trip_round(b, trips)
                else:
                    search_round(b)
        finally:
            for trip in trips:
                try:
                    b.call("reset_demo_data", {"trip_id": trip})
                except Exception as e:  # report, never hide
                    b.notes.append(f"reset of a throwaway trip failed: {type(e).__name__}")
    text = report(b, meta, args.flow, args.n, args.label)
    print(text)
    if args.out:
        path = Path(args.out)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
