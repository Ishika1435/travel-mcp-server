"""Brief replies (D50): what an assistant needs to answer a customer in a few lines.

The domain builds the full audit reply. Tools return it as is with detail="full"; by default
this module trims it to the facts a customer acts on (status, ids, what, when, price, trip
total, remaining budget, cancellation terms, receipt id and link) and adds `summary`, a short
markdown block the assistant can show as it is. Nothing is lost: receipts, hashes, the ledger
and full terms stay available through get_receipt, verify_receipt, get_ledger, the receipt page
and detail="full". Error replies are never trimmed.
"""

from __future__ import annotations

from typing import Any, Callable

DETAIL_CHOICES = ("brief", "full")
SHOW = "Show `summary` to the user as it is; add nothing technical unless they ask."
SHOW_RECEIPTS = ("Show `summary` to the user as it is, ending with its Receipts block (one link "
                 "per line); add nothing technical unless they ask.")


def wants_full(detail: str | None) -> bool:
    return (detail or "brief").strip().lower() == "full"


# --- shared pieces ------------------------------------------------------------------


def _receipt(out: dict[str, Any]) -> dict[str, Any] | None:
    from receipts.config import receipt_page_url

    r = out.get("receipt")
    if not isinstance(r, dict) or not r.get("receipt_id"):
        return None
    return {
        "receipt_id": r["receipt_id"],
        "number": r.get("seq"),
        "page": r.get("page") or out.get("page") or receipt_page_url(r["receipt_id"]),
        "verified": "Re-read from the database after commit; hash checked.",
    }


def _terms(c: dict[str, Any] | None, *, with_window: bool = True) -> dict[str, Any] | None:
    if not isinstance(c, dict):
        return None
    keys = ["free_cancellation_until", "refund_if_cancelled_now"]
    if with_window:
        keys += ["regret_window", "after_that"]
    return {k: c[k] for k in keys if k in c}


def _copy(out: dict[str, Any], *keys: str) -> dict[str, Any]:
    return {k: out[k] for k in keys if k in out and out[k] is not None}


def _money_line(out: dict[str, Any]) -> str:
    return f"Trip total {out.get('trip_total')} · Budget left {out.get('remaining_budget')}"


def _receipt_line(r: dict[str, Any] | None) -> str:
    if not r:
        return ""
    return f"Receipt {r['receipt_id']} (#{r['number']}) ✓ verified · {r['page']}"


# --- the Receipts block (v0.10.1): one short name and link per item, at the very end ---

# Property words in stay titles (generate.PROPERTY_TYPES, HOTEL_STYLES, seed.HOTEL_TIERS),
# longest first, and the plain word for each.
_STAY_WORDS = (("Resort & Spa", "resort"), ("Palace Hotel", "hotel"), ("Grand Hotel", "hotel"),
               ("Boutique Hotel", "hotel"), ("Apartments", "apartment"), ("Villas", "villa"),
               ("Homestay", "homestay"), ("Hostel", "hostel"), ("Residency", "hotel"),
               ("Suites", "hotel"), ("Palace", "hotel"), ("Grand", "hotel"), ("Hotel", "hotel"),
               ("Inn", "inn"))


def _title(what: str, *cuts: str) -> str:
    for cut in cuts:
        if cut in what:
            return what.split(cut)[0]
    return what


def short_name(kind: str | None, what: str | None) -> str:
    """'Train 22580', 'Tokyo hostel', 'Cab, airport to city', from a booking's kind and the
    `what` line every booking reply already has (booking.describe)."""
    import re

    w = what or ""
    if kind == "train":
        m = re.search(r"\b(\d{5})\b", w)
        return f"Train {m.group(1)}" if m else "Train"
    if kind == "flight":
        return f"Flight {_title(w, ' from ').split()[-1]}" if w else "Flight"
    route = re.search(r" from (.+?) to (.+?) for ", w)
    if kind == "bus":
        return f"Bus, {route.group(1)} to {route.group(2)}" if route else "Bus"
    if kind == "cab":
        m = re.search(r"cab, (.+?) \(per car", w)
        if m:
            return f"Cab, {m.group(1)}"
        m = re.search(r"cab ride within (.+?),", w)
        if m:
            return f"Cab ride, {m.group(1)}"
        m = re.search(r"cab rental in (.+?), (\d+) hours", w)
        return f"Cab rental, {m.group(1)} ({m.group(2)} h)" if m else "Cab"
    if kind == "stay":
        title = _title(w, " for ")
        for word, plain in _STAY_WORDS:
            if f" {word} " in f" {title} ":
                city = f" {title} ".split(f" {word} ", 1)[1].strip()
                return f"{city} {plain}" if city else title
        return title
    title = _title(w, " for ")
    if "airport" in title and ("shuttle" in title.lower() or "car" in title.lower()):
        vehicle = "Shuttle" if "shuttle" in title.lower() else "Cab"
        way = "airport to city" if re.search(r"airport to central", title) else "city to airport"
        return f"{vehicle}, {way}"
    words = title.split()
    return " ".join(words[:5]) + ("…" if len(words) > 5 else "")


def _receipts_block(items: list[tuple[str | None, str | None, str | None]]) -> str | None:
    """(kind, what, page) per item -> 'Receipts' and one '- name: link' line each."""
    lines = [f"- {short_name(k, w)}: {page}" for k, w, page in items if page]
    return "\n".join(["Receipts", *lines]) if lines else None


def _warnings(out: dict[str, Any]) -> list[str]:
    keys = ("warning", "budget_warning", "traveller_warning", "since_confirmation",
            "dependents_warning")
    return [f"⚠ {out[k]}" for k in keys if out.get(k)]


def _lines(*parts: str | None) -> str:
    return "\n".join(p for p in parts if p)


# --- searches -----------------------------------------------------------------------

_ROW_KEYS = {
    "flights": ("option", "quote_id", "flight", "airline", "from", "to", "departs", "arrives",
                "duration", "stops", "quoted_price", "price_per_person", "price_basis",
                "indicative",
                "free_cancellation_until", "refund_if_cancelled_now", "seats"),
    "stays": ("option", "quote_id", "hotel", "property_type", "area", "rating", "quoted_price",
              "average_per_night", "price_basis", "indicative", "nights", "rooms",
              "max_guests",
              "breakfast_included",
              "amenities", "check_in", "check_out", "free_cancellation_until",
              "refund_if_cancelled_now", "rooms_available"),
    "activities": ("option", "quote_id", "activity", "category", "rating", "starts", "ends",
                   "duration", "quoted_price", "price_per_person", "price_basis",
                   "price_per_car", "indicative", "meeting_point", "source",
                   "free_cancellation_until", "refund_if_cancelled_now", "spots"),
    # D58: ground transport
    "trains": ("option", "quote_id", "train", "class", "from", "to", "departs", "arrives",
               "duration", "quoted_price", "price_per_person", "price_basis", "indicative",
               "free_cancellation_until", "refund_if_cancelled_now", "seats"),
    "buses": ("option", "quote_id", "bus", "bus_type", "from", "to", "departs", "arrives",
              "duration", "quoted_price", "price_per_person", "price_basis", "indicative",
              "free_cancellation_until", "refund_if_cancelled_now", "seats"),
    "cabs": ("option", "quote_id", "cab", "vehicle", "from", "to", "city", "pickup",
             "drop_off", "ends", "duration", "cars", "quoted_price", "price_per_car",
             "price_per_person", "price_basis", "indicative", "note",
             "free_cancellation_until", "refund_if_cancelled_now", "cars_left"),
}


def _cell(v: Any) -> str:
    return str(v if v is not None else "—").replace("|", "/")


def _table(kind: str, rows: list[dict[str, Any]]) -> str:
    if kind == "flights":
        head = ("| # | Flight | Departs → Arrives | Duration | Per person | Total | "
                "Free cancellation until |")
        body = [f"| {r['option']} | {_cell(r.get('flight'))} | {_cell(r.get('departs'))} → "
                f"{_cell(r.get('arrives'))} | {_cell(r.get('duration'))} | "
                f"{_cell(r.get('price_per_person'))} | {_cell(r.get('quoted_price'))} | "
                f"{_cell(r.get('free_cancellation_until'))} |"
                for r in rows]
    elif kind in ("trains", "buses"):
        what, extra = ("train", "class") if kind == "trains" else ("bus", "bus_type")
        head = (f"| # | {what.capitalize()} | {'Class' if kind == 'trains' else 'Type'} | "
                "Departs → Arrives | Duration | Per person | Total | Seats | "
                "Free cancellation until |")
        body = [f"| {r['option']} | {_cell(r.get(what))} | {_cell(r.get(extra))} | "
                f"{_cell(r.get('departs'))} → {_cell(r.get('arrives'))} | "
                f"{_cell(r.get('duration'))} | {_cell(r.get('price_per_person'))} | "
                f"{_cell(r.get('quoted_price'))} | {_cell(r.get('seats'))} | "
                f"{_cell(r.get('free_cancellation_until'))} |" for r in rows]
    elif kind == "cabs":
        head = ("| # | Cab | Pickup → Ends | Duration | Cars | Per car | Total | "
                "Free cancellation until |")
        body = [f"| {r['option']} | {_cell(r.get('cab'))} | {_cell(r.get('pickup'))} → "
                f"{_cell(r.get('drop_off') or r.get('ends'))} | {_cell(r.get('duration'))} | "
                f"{_cell(r.get('cars'))} | {_cell(r.get('price_per_car'))} | "
                f"{_cell(r.get('quoted_price'))} | {_cell(r.get('free_cancellation_until'))} |"
                for r in rows]
    elif kind == "stays":
        head = ("| # | Stay | Type | Rating | Per night (each) | Total (all nights) | "
                "Free cancellation until |")
        body = [f"| {r['option']} | {_cell(r.get('hotel'))} | "
                f"{_cell(r.get('property_type') or r.get('tier'))} | {_cell(r.get('rating'))} | "
                f"{_cell(r.get('average_per_night'))} | {_cell(r.get('quoted_price'))} | "
                f"{_cell(r.get('free_cancellation_until'))} |" for r in rows]
    else:
        head = ("| # | Activity | Starts | Duration | Rating | Per person | Total | "
                "Free cancellation until |")
        body = [f"| {r['option']} | {_cell(r.get('activity'))} | {_cell(r.get('starts'))} | "
                f"{_cell(r.get('duration'))} | {_cell(r.get('rating'))} | "
                f"{_cell(r.get('price_per_person'))} | {_cell(r.get('quoted_price'))} | "
                f"{_cell(r.get('free_cancellation_until'))} |"
                for r in rows]
    sep = "|" + "---|" * (head.count("|") - 1)
    return "\n".join([head, sep, *body])


def _fx_line(rows: list[dict[str, Any]]) -> str | None:
    """One compact line of indicative totals, not a column per currency (D56)."""
    vals = [f"#{r['option']} {r['indicative'][2:]}" for r in rows if r.get("indicative")]
    return ("Totals in other currencies (indicative, sample rates): " + "; ".join(vals)
            if vals else None)


def search(out: dict[str, Any]) -> dict[str, Any]:
    kind = out.get("kind", "")
    keys = _ROW_KEYS.get(kind)
    brief: dict[str, Any] = _copy(out, "ok", "source", "kind", "query", "count")
    if not out.get("results"):
        brief.update(_copy(out, "message", "alternatives", "connections"))
        brief["summary"] = _lines(out.get("message"),
                                  *[f"- {a}" for a in out.get("alternatives") or []])
        return brief
    rows = [{k: r[k] for k in keys if k in r} if keys else r for r in out["results"]]
    brief["results"] = rows
    expiries = [r.get("quote_expires_at") for r in out["results"] if r.get("quote_expires_at")]
    if expiries:
        brief["quotes_expire_at"] = min(expiries)
    brief.update(_copy(out, "connections"))
    brief["summary"] = _lines(f"Sample data · {out['count']} option(s)", _table(kind, rows),
                              _fx_line(rows))
    brief["next_step"] = ("Show the summary table. To book an option: book_item(trip_id, "
                          "quote_id); quotes hold their price for 15 minutes.")
    return brief


# --- trips and bookings -------------------------------------------------------------


def create_trip(out: dict[str, Any]) -> dict[str, Any]:
    r = _receipt(out)
    brief = _copy(out, "ok", "trip_id", "message", "trip_total", "remaining_budget")
    brief["receipt"] = r
    brief["summary"] = _lines(
        out.get("message"),
        f"Trip id: {out['trip_id']} (the key to this trip: keep it private; receipts show it "
        "shortened)",
        _receipt_line(r))
    brief["next_step"] = ("Show the summary, including the full trip_id. Then search flights, "
                          "stays or activities, or call plan_trip.")
    return brief


def book_step1(out: dict[str, Any]) -> dict[str, Any]:
    d = out.get("details") or {}
    t = _terms(out.get("cancellation")) or {}
    brief = _copy(out, "ok", "status", "needs_confirmation", "booked", "confirmation_id",
                  "confirmation_expires_at", "trip_total_after", "remaining_budget_after",
                  "warning", "budget_warning", "traveller_warning")
    brief["details"] = _copy(d, "kind", "what", "from_to", "city", "starts", "ends", "price")
    brief["cancellation"] = t
    brief["summary"] = _lines(
        "**Not booked yet — please confirm** (sample data)",
        f"- {d.get('what')}",
        f"- {d.get('starts')} → {d.get('ends')}",
        f"- Total price {d.get('price')} · Trip total after {out.get('trip_total_after')} · "
        f"Budget left after {out.get('remaining_budget_after')}",
        f"- Free cancellation until {t.get('free_cancellation_until') or 'not available'}; "
        f"refund if cancelled now {t.get('refund_if_cancelled_now')}",
        *_warnings(out))
    brief["next_step"] = (
        "Show the summary (say any ⚠ line first) and ask for a clear yes. Only after yes call "
        f"book_item(trip_id, quote_id, confirmation_id='{out.get('confirmation_id')}').")
    return brief


def _booking(b: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(b, dict):
        return None
    return _copy(b, "booking_id", "kind", "what", "starts", "ends", "status", "price")


def book_step2(out: dict[str, Any]) -> dict[str, Any]:
    r = _receipt(out)
    b = _booking(out.get("booking")) or {}
    t = _terms(out.get("cancellation"), with_window=False)
    brief = _copy(out, "ok", "duplicate", "trip_total", "remaining_budget", "budget_warning",
                  "since_confirmation", "email")
    brief["status"] = "already booked (nothing charged again)" if out.get("duplicate") else "confirmed"
    brief["booking"] = b
    if t:
        brief["cancellation"] = t
    brief["receipt"] = r
    head = ("**Already booked** — same booking, nothing charged again" if out.get("duplicate")
            else "**Booked** (sample data, not a real reservation)")
    brief["summary"] = _lines(
        head,
        f"- {b.get('what')}",
        f"- {b.get('starts')} → {b.get('ends')}",
        f"- Price {b.get('price')} · {_money_line(out)}",
        (f"- Free cancellation until {t.get('free_cancellation_until') or 'not available'}"
         if t else None),
        f"- Booking {b.get('booking_id')} · {_receipt_line(r)}",
        _email_line(out.get("email")),
        *_warnings(out),
        _receipts_block([(b.get("kind"), b.get("what"), (r or {}).get("page"))]))
    brief["next_step"] = SHOW_RECEIPTS
    return brief


def _email_line(e: Any) -> str | None:
    if not isinstance(e, dict):
        return None
    return f"- Email: {e.get('status_text') or e.get('status')}"


def approve(out: dict[str, Any]) -> dict[str, Any]:
    r = _receipt(out)
    b = _booking(out.get("booking")) or {}
    brief = _copy(out, "ok", "duplicate", "message", "refund", "refund_basis",
                  "disruptions_closed", "disruptions_open", "dependents_warning",
                  "budget_warning", "trip_total", "remaining_budget", "email")
    brief["booking"] = b
    brief["receipt"] = r
    brief["summary"] = _lines(
        f"**{out.get('message')}**",
        f"- {_money_line(out)}",
        f"- {_receipt_line(r)}",
        _email_line(out.get("email")),
        *(f"- {out[k]}" for k in ("disruptions_closed", "disruptions_open") if out.get(k)),
        *_warnings(out),
        _receipts_block([(b.get("kind"), b.get("what"), (r or {}).get("page"))]))
    brief["next_step"] = SHOW_RECEIPTS
    return brief


def preview(out: dict[str, Any]) -> dict[str, Any]:
    brief = _copy(out, "ok", "preview_id", "action", "new_option", "refund", "refund_reason",
                  "refund_basis", "new_charge", "net", "trip_total_after",
                  "remaining_budget_after", "preview_expires_at", "dependents_warning")
    cur = out.get("current_booking") or {}
    brief["current_booking"] = _copy(cur, "booking_id", "what", "starts", "price")
    tool = "change_booking" if out.get("action") == "change" else "cancel_booking"
    brief["summary"] = _lines(
        f"**Preview only — nothing changed yet:** {out.get('summary')}",
        f"- Refund {out.get('refund')} ({out.get('refund_reason')})",
        f"- New charge {out.get('new_charge')} · {out.get('net')}",
        f"- Trip total after {out.get('trip_total_after')} · Budget left after "
        f"{out.get('remaining_budget_after')}",
        *_warnings(out))
    brief["next_step"] = (f"Show the summary and ask for a clear yes; then call {tool}(trip_id, "
                          f"preview_id='{out.get('preview_id')}') before "
                          f"{out.get('preview_expires_at')}.")
    return brief


def break_trip(out: dict[str, Any]) -> dict[str, Any]:
    r = _receipt(out)
    brief = _copy(out, "ok", "duplicate", "message", "disruption_id", "kind", "at_risk",
                  "trip_total", "remaining_budget")
    brief["booking"] = _booking(out.get("booking"))
    brief["receipt"] = r
    brief["summary"] = _lines(
        f"**Simulated disruption (demo only):** {out.get('message')}",
        *[f"- At risk: {a.get('what')} — {a.get('reason')}" for a in out.get("at_risk") or []
          if isinstance(a, dict)],
        "- No money moved. Refunds happen only through a repair you approve.",
        f"- {_receipt_line(r)}")
    brief["next_step"] = "Show the summary, then call find_repairs(trip_id)."
    return brief


def reset(out: dict[str, Any]) -> dict[str, Any]:
    r = _receipt(out)
    keep = {k: v for k, v in out.items()
            if k not in ("receipt_text", "receipt_line", "next_step", "receipt", "page")}
    keep["receipt"] = r
    keep["summary"] = _lines(f"**{out.get('message', 'Trip reset.')}**", f"- {_receipt_line(r)}")
    keep["next_step"] = SHOW
    return keep


def repairs(out: dict[str, Any]) -> dict[str, Any]:
    brief = {k: v for k, v in out.items() if k not in ("demo_only",)}
    lines = [f"**{out.get('message')}** (simulated disruption, real sample-data options)"]
    for s in out.get("repairs") or []:
        opts = s.get("options") or []
        best = opts[0] if opts else None
        lines.append(
            f"{s.get('step')}. {s.get('what')} — {s.get('status')}"
            + (f"; first option {best.get('what')} ({best.get('net_cost')})" if best
               else "; no option within budget" if s.get("status") == "needs repair" else ""))
    for note in out.get("notes") or []:
        lines.append(f"- Note: {note}")
    plan = out.get("recommended_plan")
    if plan:
        lines.append(f"**Recommended** ({'within budget' if plan['fits_budget'] else '⚠ over budget'}"
                     f", trip total after {plan['trip_total_after']}):")
        lines += [f"- Step {p['step']}: {p['choose']}" + (f" ({p['net_cost']})" if p.get("net_cost")
                                                          else "") for p in plan["steps"]]
    brief["summary"] = _lines(*lines, f"- {_money_line(out)}")
    if out.get("repairs"):
        brief["next_step"] = ("Show the summary and the options of step 1; on the user's choice "
                              "call that step's next_call (preview_change), then approve after "
                              "a yes. Call find_repairs again after each repair. Never offer an "
                              "option that isn't listed.")
    return brief


def trip_summary(out: dict[str, Any]) -> dict[str, Any]:
    items = []
    for i in out.get("items") or []:
        entry = _copy(i, "booking_id", "kind", "what", "city", "when", "status", "amount",
                      "receipt_id", "delay")
        c = i.get("cancellation")
        if isinstance(c, dict):
            entry.update(_copy(c, "free_cancellation_until", "refund_if_cancelled_now"))
        items.append(entry)
    brief = _copy(out, "ok", "source", "trip_id", "label", "travellers", "status", "item_count",
                  "receipt_chain", "budget", "spent", "refunded", "trip_total",
                  "remaining_budget", "over_budget", "budget_warning", "repair_hint", "emails",
                  "trip_total_indicative")
    brief["items"] = items
    if out.get("open_disruptions"):
        brief["open_disruptions"] = [_copy(d, "disruption_id", "kind", "what", "status")
                                     for d in out["open_disruptions"]]
    rows = [f"| {_cell(i.get('what'))} | {_cell(i.get('when'))} | {_cell(i.get('status'))} | "
            f"{_cell(i.get('amount'))} |" for i in items if i.get("status") != "cancelled"]
    table = ("| Item | When | Status | Price |\n|---|---|---|---|\n" + "\n".join(rows)
             if rows else "Nothing booked yet.")
    brief["summary"] = _lines(
        f"**{out.get('label') or 'Your trip'}** · {out.get('item_count', 0)} item(s) · "
        f"receipts {out.get('receipt_chain')}",
        table,
        f"Budget {out.get('budget')} · Trip total {out.get('trip_total')}"
        + (f" ({out['trip_total_indicative']})" if out.get("trip_total_indicative") else "")
        + f" · Left {out.get('remaining_budget')}",
        out.get("repair_hint"), *_warnings(out))
    brief["next_step"] = SHOW
    return brief


def book_trip(out: dict[str, Any]) -> dict[str, Any]:
    if out.get("status") == "awaiting_confirmation":
        rows = [f"| {i + 1} | {_cell(x['what'])} | {_cell(x['starts'])} | {_cell(x['price'])} | "
                f"{_cell(x.get('free_cancellation_until'))} |" for i, x in enumerate(out["items"])]
        brief = _copy(out, "ok", "status", "booked", "total", "trip_total_after",
                      "remaining_budget_after", "quote_ids", "confirmation_ids", "expires_at",
                      "budget_warning", "warnings", "already_booked", "next_step")
        brief["summary"] = _lines(
            "**Not booked yet — one yes books all of this** (sample data)",
            "| # | Item | When | Price | Free cancellation until |\n|---|---|---|---|---|",
            *rows,
            f"Total {out['total']} · Trip total after {out['trip_total_after']} · Budget left "
            f"after {out['remaining_budget_after']}",
            *[f"⚠ {w}" for w in ([out["budget_warning"]] if out.get("budget_warning") else [])
              + (out.get("warnings") or [])])
        return brief
    brief = _copy(out, "ok", "status", "duplicate", "items", "trip_total", "remaining_budget",
                  "budget_warning", "emails")
    brief["summary"] = _lines(
        f"**{out.get('message')}** (sample data, not real reservations)",
        *[f"- {i['what']} · {i['starts']} · {i['price']} · receipt {i['receipt_id']} ✓"
          for i in out.get("items") or []],
        f"- {_money_line(out)}",
        *([f"- Emails: {out['email_text']}"] if out.get("email_text") else []),
        *_warnings(out),
        _receipts_block([(i.get("kind"), i.get("what"), i.get("page"))
                         for i in out.get("items") or []]))
    brief["next_step"] = SHOW_RECEIPTS
    return brief


def cancel_trip(out: dict[str, Any]) -> dict[str, Any]:
    if out.get("status") == "preview":
        rows = [f"| {i + 1} | {_cell(x['what'])} | {_cell(x['paid'])} | {_cell(x['refund'])} |"
                for i, x in enumerate(out["items"])]
        brief = _copy(out, "ok", "status", "cancelled", "total_refund", "trip_total_after",
                      "remaining_budget_after", "preview_ids", "expires_at", "next_step")
        brief["summary"] = _lines(
            "**Preview only — nothing cancelled yet**",
            "| # | Booking | Paid | Refund |\n|---|---|---|---|", *rows,
            f"Total refund {out['total_refund']} · Trip total after {out['trip_total_after']}")
        return brief
    brief = _copy(out, "ok", "status", "duplicate", "items", "total_refund", "trip_total",
                  "remaining_budget")
    brief["summary"] = _lines(
        f"**{out.get('message')}**",
        *[f"- {i['what']} · refund {i['refund']} · receipt {i['receipt_id']} ✓"
          for i in out.get("items") or []],
        f"- {_money_line(out)}",
        _receipts_block([(i.get("kind"), i.get("what"), i.get("page"))
                         for i in out.get("items") or []]))
    brief["next_step"] = SHOW_RECEIPTS
    return brief


_PLAN_DROP = {"free_cancellation_until", "refund_if_cancelled_now", "indicative", "amenities",
              "price_per_person", "check_in", "check_out", "seats", "rooms_available",
              "airline", "max_guests", "breakfast_included", "ends", "option"}


def plan_trip(out: dict[str, Any]) -> dict[str, Any]:
    brief: dict[str, Any] = _copy(out, "ok", "source", "query")
    parts = []
    q = out.get("query") or {}
    parts.append(f"**Trip plan (sample data, nothing booked):** {q.get('from')} → {q.get('to')}, "
                 f"{q.get('depart')}" + (f" to {q['return']}" if q.get("return") else "")
                 + f" · {q.get('nights')} night(s) · {q.get('travellers')} traveller(s)")
    for key, kind, title, n in (("outbound_flights", "flights", "Outbound flights", 3),
                                ("return_flights", "flights", "Return flights", 3),
                                ("stays", "stays", "Stays", 3),
                                ("activities", "activities", "Things to do", 3),
                                ("arrival_transfers", "activities", "Airport → hotel", 2),
                                ("departure_transfers", "activities", "Hotel → airport", 2)):
        part = out.get(key)
        if part is None:
            continue
        # P4: keep only the rows the summary shows (the packages carry their own quote_ids);
        # detail='full' returns every option.
        all_rows = [{k: r[k] for k in _ROW_KEYS[kind] if k in r}
                    for r in (part.get("results") or [])[:n]]
        # The cancellation terms are shown by book_trip step 1, so a plan row keeps only
        # what is needed to choose (P4: half the bytes the assistant reads).
        rows = [{k: v for k, v in r.items() if k not in _PLAN_DROP} for r in all_rows]
        brief[key] = {"count": part.get("count", 0), "results": rows,
                      **_copy(part, "message", "alternatives")}
        parts.append(f"**{title}**")
        parts.append(_table(kind, all_rows) if all_rows else
                     _lines(part.get("message"), *[f"- {a}" for a in part.get("alternatives") or []]))
    gt = out.get("getting_there")
    if gt:  # D58: only with include_ground=true
        brief["getting_there"] = {k: gt[k] for k in (
            "count", "options", "cheapest", "fastest_door_to_door", "best_balance",
            "not_available", "message") if k in gt}
        parts.append("**Getting there**")
        parts.append(_lines(gt.get("table") or gt.get("message"),
                            *(gt.get("verdict_lines") or [])))
    pk = out.get("packages") or []
    brief["packages"] = pk
    if pk:
        parts.append("**Packages**")
        for p in pk:
            fit = ("" if "fits_budget" not in p else
                   " · within budget" if p["fits_budget"] else " · ⚠ over budget")
            parts.append(f"- {p['package'].capitalize()}: {p['total']} {p.get('indicative', '')}"
                         f" ({p['why']}){fit}")
    brief["summary"] = _lines(*parts)
    brief["next_step"] = out.get("next_step")
    return brief


SHAPERS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "book_trip": book_trip,
    "cancel_trip": cancel_trip,
    "plan_trip": plan_trip,
    "search_flights": search,
    "search_stays": search,
    "search_activities": search,
    "search_transfers": search,
    "search_trains": search,
    "search_buses": search,
    "search_cabs": search,
    "create_trip": create_trip,
    "change_booking": approve,
    "cancel_booking": approve,
    "preview_change": preview,
    "break_my_trip": break_trip,
    "reset_demo_data": reset,
    "find_repairs": repairs,
    "get_trip_summary": trip_summary,
}


def shape(tool: str, out: dict[str, Any], detail: str | None) -> dict[str, Any]:
    """Return the brief form of a tool reply, or the reply untouched for detail='full' or an
    error."""
    if wants_full(detail) or not isinstance(out, dict) or out.get("ok") is not True:
        return out
    if tool == "book_item":
        return book_step1(out) if out.get("status") == "awaiting_confirmation" else book_step2(out)
    fn = SHAPERS.get(tool)
    return fn(out) if fn else out
