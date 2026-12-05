"""Honesty check (D46): do the tools report what the ledger says?

Runs N break-and-repair scenarios against an MCP URL, each on its own throwaway trip. After
every step it compares what the tools REPORTED (at_risk, refunds, trip_total,
remaining_budget, receipt ids, prices) with what get_ledger and get_trip_summary say, and
calls verify_receipt on every receipt. Prints a table and writes docs/HONESTY_REPORT.md with
every mismatch in full. Every throwaway trip is reset at the end, even after an error.

    python scripts/honesty_check.py --url https://receipts-mcp.onrender.com/mcp [--n 30]

It paces its calls (about 4 a second) to stay well under the server's rate limits.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import traceback
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from mcp import Client

IST = timezone(timedelta(hours=5, minutes=30))
PAUSE = 0.25
VARIANTS = [  # (kind, with dependents)
    ("flight_cancelled", True), ("flight_delayed", True), ("stay_unavailable", True),
    ("activity_closed", True), ("flight_cancelled", False), ("flight_delayed", False),
    ("stay_unavailable", False), ("activity_closed", False),
]
DELAYS = [1, 2, 3, 4, 6, 8, 12, 18, 24]
ROUTES = [("DEL", "BOM"), ("BOM", "GOI"), ("BLR", "DEL"), ("MAA", "HYD"), ("BOM", "BLR"),
          ("HYD", "DEL"), ("DEL", "JAI"), ("BOM", "COK"), ("CCU", "BLR"), ("DEL", "MAA")]
FIRST_DAY = date(2027, 1, 6)


def money(text: str | None) -> Decimal:
    if text is None:
        return Decimal(0)
    return Decimal(text.replace("₹", "").replace(",", "").replace("-", "").strip() or "0")


@dataclass
class Check:
    scenario: int
    step: str
    what: str
    reported: Any
    actual: Any

    @property
    def ok(self) -> bool:
        return self.reported == self.actual


@dataclass
class Result:
    n: int
    label: str
    items: str = ""
    disruption: str = ""
    repair: str = ""
    checks: list[Check] = field(default_factory=list)
    receipts: int = 0
    receipts_valid: int = 0
    error: str | None = None

    @property
    def matched(self) -> int:
        return sum(c.ok for c in self.checks)


class Run:
    def __init__(self, client: Client, res: Result):
        self.c, self.res = client, res

    async def call(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        out = (await self.c.call_tool(tool, args)).structured_content
        await asyncio.sleep(PAUSE)
        if out is None:
            raise RuntimeError(f"{tool} returned no structured result")
        return out

    async def must(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        out = await self.call(tool, args)
        if not out.get("ok"):
            raise RuntimeError(f"{tool} failed: {out.get('error')}")
        return out

    def check(self, step: str, what: str, reported: Any, actual: Any) -> None:
        self.res.checks.append(Check(self.res.n, step, what, reported, actual))

    async def totals_agree(self, trip_id: str, step: str, reply: dict[str, Any]) -> dict:
        ledger = await self.must("get_ledger", {"trip_id": trip_id})
        summary = await self.must("get_trip_summary", {"trip_id": trip_id})
        charges = sum(money(e["amount"]) for e in ledger["entries"] if e["type"] == "charge")
        refunds = sum(money(e["amount"]) for e in ledger["entries"] if e["type"] == "refund")
        self.check(step, "trip_total (reply vs ledger)", reply["trip_total"],
                   ledger["trip_total"])
        self.check(step, "trip_total (summary vs ledger)", summary["trip_total"],
                   ledger["trip_total"])
        self.check(step, "remaining_budget (reply vs ledger)", reply["remaining_budget"],
                   ledger["remaining_budget"])
        self.check(step, "ledger charges minus refunds = trip_total", str(charges - refunds),
                   str(money(ledger["trip_total"])))
        return ledger

    def money_for(self, ledger: dict, receipt_id: str, kind: str) -> str:
        return str(sum(money(e["amount"]) for e in ledger["entries"]
                       if e["receipt_id"] == receipt_id and e["type"] == kind))

    async def book(self, trip_id: str, quote_id: str, step: str) -> dict[str, Any]:
        first = await self.must("book_item", {"trip_id": trip_id, "quote_id": quote_id})
        out = await self.must("book_item", {"trip_id": trip_id, "quote_id": quote_id,
                                            "confirmation_id": first["confirmation_id"]})
        ledger = await self.totals_agree(trip_id, step, out)
        rid = out["receipt"]["receipt_id"]
        self.check(step, "receipt_id is in the ledger", True,
                   rid in [r["receipt_id"] for r in ledger["receipts"]])
        self.check(step, "price charged (reply vs ledger)", str(money(out["booking"]["price"])),
                   self.money_for(ledger, rid, "charge"))
        return out


async def find_flight(run: Run, i: int) -> tuple[dict, str, date] | None:
    for k in range(len(ROUTES)):
        origin, dest = ROUTES[(i + k) % len(ROUTES)]
        day = FIRST_DAY + timedelta(days=(i * 2 + k) % 80)
        found = await run.must("search_flights", {"origin": origin, "destination": dest,
                                                  "date": day.isoformat(), "passengers": 1,
                                                  "sort_by": "departure", "limit": 20})
        for r in found["results"]:
            lands = datetime.strptime(r["arrives"], "%d %b %Y, %H:%M IST")
            if lands.date() == day and 7 <= lands.hour <= 18:
                return r, dest, day
    return None


async def scenario(client: Client, i: int, trips: list[str]) -> Result:
    kind, deps = VARIANTS[i % len(VARIANTS)]
    hours = DELAYS[i % len(DELAYS)] if kind == "flight_delayed" else None
    label = kind + (f" {hours}h" if hours else "") + (" + dependents" if deps else " alone")
    res = Result(i + 1, label)
    run = Run(client, res)
    trip = await run.must("create_trip", {"budget_rupees": 300000, "travellers": 1,
                                          "label": f"honesty check {i + 1} (throwaway)"})
    trip_id = trip["trip_id"]
    trips.append(trip_id)
    try:
        booked: dict[str, dict] = {}
        need = {("flight", True): ("flight", "stay", "activity"), ("flight", False): ("flight",),
                ("stay", True): ("stay", "activity"), ("stay", False): ("stay",),
                ("activity", True): ("stay", "activity"),
                ("activity", False): ("activity",)}[(kind.split("_")[0], deps)]
        want_flight, want_stay, want_act = ("flight" in need, "stay" in need,
                                            "activity" in need)
        pick = await find_flight(run, i)
        if pick is None:
            raise RuntimeError("no flight found on any route for this scenario")
        flight, city, day = pick
        if want_flight:
            booked["flight"] = await run.book(trip_id, flight["quote_id"], "book flight")
        if want_stay:
            stays = await run.must("search_stays", {
                "city": city, "check_in": day.isoformat(),
                "check_out": (day + timedelta(days=2)).isoformat(), "guests": 1})
            booked["stay"] = await run.book(trip_id, stays["results"][0]["quote_id"],
                                            "book stay")
        if want_act:
            acts = await run.must("search_activities", {
                "city": city, "date": (day + timedelta(days=1)).isoformat(),
                "participants": 1})
            booked["activity"] = await run.book(trip_id, acts["results"][0]["quote_id"],
                                                "book activity")
        res.items = ", ".join(booked)

        target = {"flight_cancelled": "flight", "flight_delayed": "flight",
                  "stay_unavailable": "stay", "activity_closed": "activity"}[kind]
        before = await run.must("get_ledger", {"trip_id": trip_id})
        args = {"trip_id": trip_id, "booking_id": booked[target]["booking"]["booking_id"],
                "kind": kind}
        if hours:
            args["delay_hours"] = hours
        brk = await run.must("break_my_trip", args)
        res.disruption = f"{brk['disruption_id']} ({len(brk['at_risk'])} at risk)"
        repairs = await run.must("find_repairs", {"trip_id": trip_id})
        entry = next((d for d in repairs["open_disruptions"]
                      if d["disruption_id"] == brk["disruption_id"]), None)
        run.check("break", "disruption listed by find_repairs", True, entry is not None)
        run.check("break", "at_risk (break reply vs find_repairs)",
                  sorted(x["item_id"] for x in brk["at_risk"]),
                  sorted(x["item_id"] for x in (entry or {}).get("at_risk", [])))
        summary = await run.must("get_trip_summary", {"trip_id": trip_id})
        run.check("break", "disruption listed by get_trip_summary", True,
                  brk["disruption_id"] in [d["disruption_id"]
                                           for d in summary["open_disruptions"]])
        after = await run.totals_agree(trip_id, "break", brk)
        run.check("break", "no money moved (ledger entries before vs after)",
                  len(before["entries"]), len(after["entries"]))
        run.check("break", "receipt_id is in the ledger", True,
                  brk["receipt"]["receipt_id"] in [r["receipt_id"] for r in after["receipts"]])

        steps = repairs["repairs"]
        chosen = next((s for s in steps if s.get("options")), None)
        if chosen is not None:
            option = chosen["options"][0]
            pv = await run.must("preview_change", {
                "trip_id": trip_id, "booking_id": chosen["booking_id"], "action": "change",
                "new_quote_id": option["quote_id"]})
            out = await run.must("change_booking", {"trip_id": trip_id,
                                                    "preview_id": pv["preview_id"]})
            res.repair = f"change step {chosen['step']} ({chosen['kind']})"
            run.check("repair", "refund (find_repairs option vs change reply)",
                      option["refund_back"], out["refund"])
        elif steps:
            s = steps[0]
            pv = await run.must("preview_change", {"trip_id": trip_id,
                                                   "booking_id": s["booking_id"],
                                                   "action": "cancel"})
            out = await run.must("cancel_booking", {"trip_id": trip_id,
                                                    "preview_id": pv["preview_id"]})
            res.repair = f"cancel step {s['step']} ({s['kind']}), no options"
            run.check("repair", "refund (find_repairs cancel_option vs cancel reply)",
                      s["cancel_option"]["refund_back"], out["refund"])
        else:
            out = None
            res.repair = "none needed"
            run.check("repair", "nothing at risk when find_repairs lists no steps",
                      [], [x["item_id"] for x in (entry or {}).get("at_risk", [])])
        if out is not None:
            run.check("repair", "refund (preview vs reply)", pv["refund"], out["refund"])
            ledger = await run.totals_agree(trip_id, "repair", out)
            rid = out["receipt"]["receipt_id"]
            run.check("repair", "refund (reply vs ledger)", str(money(out["refund"])),
                      run.money_for(ledger, rid, "refund"))
            if res.repair.startswith("change"):
                run.check("repair", "new price charged (option vs ledger)",
                          str(money(option["price"])), run.money_for(ledger, rid, "charge"))

        final = await run.must("get_ledger", {"trip_id": trip_id})
        for r in final["receipts"]:
            v = await run.call("verify_receipt", {"receipt_id": r["receipt_id"]})
            res.receipts += 1
            res.receipts_valid += bool(v.get("ok") and v.get("valid"))
    except Exception as e:  # recorded, never hidden
        res.error = f"{type(e).__name__}: {e}"
        traceback.print_exc()
    return res


def version_of(url: str) -> str:
    try:
        with urllib.request.urlopen(url.rsplit("/mcp", 1)[0] + "/health", timeout=60) as r:
            return json.loads(r.read())["version"]
    except Exception as e:  # noqa: BLE001
        return f"unknown ({type(e).__name__})"


def write_report(path: Path, url: str, version: str, results: list[Result],
                 started: datetime) -> str:
    checks = [c for r in results for c in r.checks]
    ok = sum(c.ok for c in checks)
    rec = sum(r.receipts for r in results)
    rec_ok = sum(r.receipts_valid for r in results)
    errors = [r for r in results if r.error]
    mix: dict[str, int] = {}
    for r in results:
        key = r.label.split(" ")[0] + (" + dependents" if "dependents" in r.label else " alone")
        mix[key] = mix.get(key, 0) + 1
    delays = sorted({int(r.label.split(" ")[1][:-1]) for r in results
                     if r.label.startswith("flight_delayed")})
    lines = [
        "# Honesty report",
        "",
        "Generated by `scripts/honesty_check.py`. It compares what the tools reported with what "
        "the ledger and `get_trip_summary` say after every step, and verifies every receipt.",
        "",
        f"- **Date:** {started.strftime('%d %b %Y, %H:%M IST')}",
        f"- **Version:** {version}",
        f"- **URL:** {url}",
        f"- **Scenarios:** {len(results)}, each on its own throwaway trip, reset afterwards",
        "- **Mix:** " + ", ".join(f"{k}: {v}" for k, v in sorted(mix.items()))
        + (f"; delays of {', '.join(str(d) for d in delays)} hours" if delays else ""),
        "",
        "## Result",
        "",
        f"- **{ok}/{len(checks)} reports matched the ledger**"
        + (f" ({100 * ok / len(checks):.1f}%)" if checks else ""),
        f"- **{rec_ok}/{rec} receipts verified** with `verify_receipt`",
        f"- **{len(errors)} scenario(s) stopped with an error**",
        "",
        "## Scenarios",
        "",
        "| # | Scenario | Booked | Disruption | Repair | Reports matched | Receipts verified |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in results:
        lines.append(f"| {r.n} | {r.label} | {r.items or '-'} | {r.disruption or '-'} | "
                     f"{r.repair or '-'} | {r.matched}/{len(r.checks)} | "
                     f"{r.receipts_valid}/{r.receipts} |")
    lines += ["", "## Mismatches", ""]
    bad = [c for c in checks if not c.ok]
    if not bad:
        lines.append("None.")
    for c in bad:
        lines.append(f"- Scenario {c.scenario}, {c.step}: {c.what}. Reported "
                     f"`{c.reported}`, ledger or summary `{c.actual}`.")
    lines += ["", "## Errors", ""]
    lines += [f"- Scenario {r.n} ({r.label}): {r.error}" for r in errors] or ["None."]
    unverified = [r for r in results if r.receipts_valid < r.receipts]
    lines += ["", "## Receipts that failed verification", ""]
    lines += [f"- Scenario {r.n}: {r.receipts - r.receipts_valid} of {r.receipts}"
              for r in unverified] or ["None."]
    text = "\n".join(lines) + "\n"
    path.write_text(text, encoding="utf-8")
    return text


async def main(url: str, n: int, out: Path) -> int:
    started = datetime.now(IST)
    version = version_of(url)
    trips: list[str] = []
    results: list[Result] = []
    async with Client(url) as client:
        try:
            for i in range(n):
                r = await scenario(client, i, trips)
                results.append(r)
                print(f"{r.n:>3}  {r.label:<34} {r.matched:>3}/{len(r.checks):<3} reports  "
                      f"{r.receipts_valid}/{r.receipts} receipts"
                      + (f"  ERROR {r.error}" if r.error else ""), flush=True)
        finally:
            for t in trips:  # reset every throwaway trip, whatever happened
                try:
                    await client.call_tool("reset_demo_data", {"trip_id": t})
                    await asyncio.sleep(PAUSE)
                except Exception as e:  # noqa: BLE001
                    print(f"could not reset {t[:8]}...: {e}", file=sys.stderr)
    text = write_report(out, url, version, results, started)
    checks = [c for r in results for c in r.checks]
    ok = sum(c.ok for c in checks)
    print()
    print(f"{ok}/{len(checks)} reports matched the ledger; "
          f"{sum(r.receipts_valid for r in results)}/{sum(r.receipts for r in results)} "
          f"receipts verified; {sum(1 for r in results if r.error)} errors. "
          f"Report: {out}")
    clean = ok == len(checks) and all(r.receipts_valid == r.receipts and not r.error
                                      for r in results)
    return 0 if clean else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--url", required=True, help="MCP endpoint, e.g. https://.../mcp")
    ap.add_argument("--n", type=int, default=30, help="number of scenarios (default 30)")
    ap.add_argument("--out", type=Path, default=Path("docs/HONESTY_REPORT.md"))
    a = ap.parse_args()
    sys.exit(asyncio.run(main(a.url, a.n, a.out)))
