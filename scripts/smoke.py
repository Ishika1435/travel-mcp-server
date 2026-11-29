"""Smoke-test a deployed /mcp endpoint with raw JSON-RPC (no MCP SDK needed).

Uses the 2025-06-18 handshake that current Claude and ChatGPT connectors send, so it
also checks the server still accepts handshake-era clients.

    python scripts/smoke.py https://<host>/mcp
"""

from __future__ import annotations

import json
import sys
import time

import httpx

HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def rpc(client: httpx.Client, url: str, method: str, params: dict | None = None, id_: int | None = 1):
    body = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        body["params"] = params
    if id_ is not None:
        body["id"] = id_
    t = time.perf_counter()
    r = client.post(url, json=body, headers=HEADERS)
    ms = (time.perf_counter() - t) * 1000
    if r.status_code in (401, 403):
        sys.exit(f"FAIL {method}: HTTP {r.status_code} (auth must never be required)")
    if id_ is None:
        return None, ms
    r.raise_for_status()
    text = r.text
    if r.headers.get("content-type", "").startswith("text/event-stream"):
        text = next(line[5:] for line in text.splitlines() if line.startswith("data:"))
    return json.loads(text), ms


def main(url: str) -> None:
    with httpx.Client(timeout=90) as c:
        health = c.get(url.rsplit("/mcp", 1)[0] + "/health")
        print("health", health.status_code, health.text)
        init, ms = rpc(c, url, "initialize", {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "smoke", "version": "0"},
        })
        print(f"initialize {ms:.0f}ms ->", init["result"]["protocolVersion"], init["result"]["serverInfo"])
        rpc(c, url, "notifications/initialized", id_=None)
        tools, ms = rpc(c, url, "tools/list", {}, 2)
        print(f"tools/list {ms:.0f}ms ->", [t["name"] for t in tools["result"]["tools"]])
        res, ms = rpc(c, url, "tools/call", {"name": "ping", "arguments": {}}, 3)
        print(f"ping {ms:.0f}ms ->", res["result"].get("structuredContent") or res["result"]["content"])
        assert not res["result"].get("isError"), res
        names = [t["name"] for t in tools["result"]["tools"]]
        if "search_flights" in names:
            args = {"origin": "Delhi", "destination": "Mumbai", "date": "2027-01-20"}
            res, ms = rpc(c, url, "tools/call", {"name": "search_flights", "arguments": args}, 4)
            out = res["result"]["structuredContent"]
            print(f"search_flights {ms:.0f}ms (server {out.get('server_ms')}ms) -> "
                  f"ok={out['ok']} count={out.get('count')} "
                  f"first={out['results'][0]['flight'] if out.get('results') else None}")
            assert out["ok"] and out["count"] > 0, out
    print("SMOKE OK")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000/mcp")
