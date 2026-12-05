"""MCP server entry point. Tools stay thin; domain logic lives in receipts.domain."""

from __future__ import annotations

import logging
import os
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Annotated, Any, Callable

import anyio.to_thread
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import Field, ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse

from receipts import __version__, ratelimit
from receipts.config import IST, WINDOW_START, receipt_page_url
from receipts.domain import search
from receipts.domain.cities import city_list
from receipts.domain.formatting import window_text
from receipts.errors import plain_validation_error, safe_tool

logging.basicConfig(level=logging.INFO)

INSTRUCTIONS = f"""\
Receipts, Not Promises: plan, book, change and cancel a trip within India.
All inventory is sample data (synthetic flights, stays and activities) for 10 cities:
{city_list()}. Travel dates {window_text()}. Prices are in Indian rupees, times in IST.
Flow: create_trip (budget) -> search_flights / search_stays / search_activities ->
book_item(trip_id, quote_id) for details and terms -> user says yes ->
book_item(trip_id, quote_id, confirmation_id) -> get_trip_summary / get_ledger -> verify_receipt(receipt_id).
Every search result has a quote_id that holds its price for 15 minutes, and its
cancellation terms. Never book without the user's yes to the details and terms. Every booking returns
a receipt re-read from the database, chained by hash to the trip's earlier receipts.
Every result has ok: true or ok: false. When ok is false, tell the user the error in plain
words and offer the alternatives it lists. After each booking, tell the user what changed,
the trip total and the remaining budget. To test repairs, break_my_trip (demo only) simulates
a provider disruption on one booking; find_repairs then lists real options in repair order,
applied through preview_change and change_booking or cancel_booking.
When the user asks which option to take, compare_options ranks 2 to 5 quotes of one kind and
gives the reason; read its explanation out. split_costs shares the net spend between people.
Both only read.
reset_demo_data resets exactly one trip by trip_id;
there is no way to reset all trips, so never offer a system-wide reset. No login is needed."""

READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=False)

class ReceiptsServer(MCPServer):
    """B7: arguments of the wrong type, null or missing get the same plain ok: false result
    as every other mistake, instead of the SDK's raw validation text."""

    async def call_tool(self, name: str, arguments: dict[str, Any], context: Any = None) -> Any:
        try:
            return await super().call_tool(name, arguments, context)
        except ToolError as e:
            tool = self._tool_manager.get_tool(name)
            if tool is None or not isinstance(e.__cause__, ValidationError):
                raise
            return tool.fn_metadata.convert_result(plain_validation_error(
                name, tool.parameters, e.__cause__.errors(include_url=False)))


mcp = ReceiptsServer(
    name="receipts-not-promises",
    title="Receipts, Not Promises",
    instructions=INSTRUCTIONS,
    version=__version__,
)


def _now() -> datetime:
    return datetime.now(IST)


def _timed(fn: Callable[[Any], dict[str, Any]]) -> dict[str, Any]:
    """Run fn(session) in one transaction and report how long the server took (D19).

    A DomainError rolls the transaction back, so a failed search writes no quotes.
    """
    from receipts.db import session_scope

    started = time.perf_counter()
    with session_scope() as session:
        out = fn(session)
    out["server_ms"] = int((time.perf_counter() - started) * 1000)
    return out


@mcp.tool(
    description=(
        "Check that the travel server is up. Takes no input. Returns the server version and the "
        "current time in IST. Use it first if you are unsure the connection works."
    ),
    annotations=READ_ONLY,
)
@safe_tool
def ping() -> dict[str, Any]:
    return {
        "ok": True,
        "message": "Receipts, Not Promises is up.",
        "version": __version__,
        "server_time_ist": _now().strftime("%d %b %Y, %H:%M IST"),
    }


SEARCH_TERMS = (
    "Each option also has free_cancellation_until and refund_if_cancelled_now, assuming it is "
    "booked now. When showing options, give the price and these terms. Booking is two steps: "
    "book_item returns the exact details and terms for this trip with a confirmation_id, and "
    "books only when called again with it after the user says yes."
)
CityArg = Annotated[str, Field(description="City name or airport code, e.g. 'Mumbai', 'BOM' or 'Bombay'.")]
DateArg = Annotated[str, Field(description="Date as YYYY-MM-DD, e.g. '2026-12-18'.")]
LimitArg = Annotated[int, Field(description="How many options to return, 1 to 20. Default 8.")]


@mcp.tool(
    description=(
        "Find one-way flights between two of the 10 sample-data cities on one date. "
        "Use it when the user wants to fly somewhere; call it once per leg for round trips. "
        "Arguments: origin and destination (city names or codes), date (YYYY-MM-DD), "
        "passengers (1-9), optional max_price_rupees per person, sort_by 'price' or 'departure'. "
        "Returns up to `limit` options, each with a quote_id, the total quoted_price for all "
        "passengers, the time the quote expires (15 minutes), departure and arrival in IST, and "
        "seats left. If nothing matches, ok is true with count 0 and a message plus alternatives "
        "such as nearby dates or a connecting city. Invalid input returns ok: false with a plain "
        "reason. " + SEARCH_TERMS
    ),
    annotations=READ_ONLY,
)
@safe_tool
def search_flights(
    origin: CityArg,
    destination: CityArg,
    date: DateArg,
    passengers: Annotated[int, Field(description="Number of travellers, 1 to 9.")] = 1,
    max_price_rupees: Annotated[
        float | None, Field(description="Optional highest fare per person, in rupees.")
    ] = None,
    sort_by: Annotated[str, Field(description="'price' (cheapest first) or 'departure' (earliest first).")] = "price",
    limit: LimitArg = 8,
) -> dict[str, Any]:
    ratelimit.check()
    return _timed(lambda s: search.search_flights(
        s, origin=origin, destination=destination, date=date, passengers=passengers,
        max_price_rupees=max_price_rupees, sort_by=sort_by, limit=limit, now=_now(),
    ))


@mcp.tool(
    description=(
        "Find hotel stays in one sample-data city for a check-in and check-out date. "
        "Use it when the user needs somewhere to sleep. Arguments: city, check_in and check_out "
        "(YYYY-MM-DD; check_out is the morning they leave), guests (1-8; rooms are worked out as "
        "2 guests per room), optional max_price_per_night_rupees, optional min_rating (1-5), "
        "sort_by 'price' or 'rating'. Only hotels with enough rooms free on every night are "
        "returned. Each option has a quote_id, the total quoted_price for all nights and rooms, "
        "the average per night, rating, area, check-in/out times in IST and rooms left. "
        "If nothing matches, ok is true with count 0 and alternatives. Invalid input returns "
        "ok: false with a plain reason. " + SEARCH_TERMS
    ),
    annotations=READ_ONLY,
)
@safe_tool
def search_stays(
    city: CityArg,
    check_in: Annotated[str, Field(description="First night, YYYY-MM-DD.")],
    check_out: Annotated[str, Field(description="Departure morning, YYYY-MM-DD; must be after check_in.")],
    guests: Annotated[int, Field(description="Number of guests, 1 to 8 (2 per room).")] = 2,
    max_price_per_night_rupees: Annotated[
        float | None, Field(description="Optional highest average price per room per night, in rupees.")
    ] = None,
    min_rating: Annotated[float | None, Field(description="Optional lowest hotel rating, 1 to 5.")] = None,
    sort_by: Annotated[str, Field(description="'price' (cheapest first) or 'rating' (best first).")] = "price",
    limit: LimitArg = 8,
) -> dict[str, Any]:
    ratelimit.check()
    return _timed(lambda s: search.search_stays(
        s, city=city, check_in=check_in, check_out=check_out, guests=guests,
        max_price_per_night_rupees=max_price_per_night_rupees, min_rating=min_rating,
        sort_by=sort_by, limit=limit, now=_now(),
    ))


@mcp.tool(
    description=(
        "Find activities and tours in one sample-data city on one date. Use it when the user "
        "wants things to do. Arguments: city, date (YYYY-MM-DD), participants (1-12), optional "
        "category (food, heritage, culture, nature or adventure), optional max_price_rupees per "
        "person, sort_by 'time', 'price' or 'rating'. Each option has a quote_id, the total "
        "quoted_price for all participants, start and end time in IST, duration, meeting point "
        "and spots left. If nothing matches, ok is true with count 0 and alternatives. "
        "Invalid input returns ok: false with a plain reason. " + SEARCH_TERMS
    ),
    annotations=READ_ONLY,
)
@safe_tool
def search_activities(
    city: CityArg,
    date: DateArg,
    participants: Annotated[int, Field(description="Number of people, 1 to 12.")] = 1,
    category: Annotated[
        str | None, Field(description="Optional: food, heritage, culture, nature or adventure.")
    ] = None,
    max_price_rupees: Annotated[
        float | None, Field(description="Optional highest price per person, in rupees.")
    ] = None,
    sort_by: Annotated[str, Field(description="'time' (earliest first), 'price' or 'rating'.")] = "time",
    limit: LimitArg = 8,
) -> dict[str, Any]:
    ratelimit.check()
    return _timed(lambda s: search.search_activities(
        s, city=city, date=date, participants=participants, category=category,
        max_price_rupees=max_price_rupees, sort_by=sort_by, limit=limit, now=_now(),
    ))


TripArg = Annotated[str, Field(description="The trip_id from create_trip, e.g. 'trp_Ab3...'.")]
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True,
                        openWorldHint=False)


def _in_session(fn: Callable[[Any], dict[str, Any]]) -> dict[str, Any]:
    from receipts.db import session_scope

    with session_scope() as session:
        return fn(session)


@mcp.tool(
    description=(
        "Start a new trip with a total budget. Call this once, before booking anything. "
        "Arguments: budget_rupees (total for the whole trip, in rupees), travellers (1-9), "
        "optional home_city, optional label (a short name such as 'Goa New Year') and optional "
        "preferences (free text such as 'vegetarian, no early flights'). Returns the trip_id, "
        "which is the only key to this trip: keep it and pass it to every later call. Show "
        "the user the FULL trip_id and tell them it is the key to resume this trip in any "
        "chat; receipts show only a shortened id, so this is the one place it appears in "
        "full. Also "
        "returns receipt #1 of the trip's receipt chain. Next: search, then book_item(trip_id, "
        "quote_id). Invalid input returns ok: false with a plain reason."
    ),
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False,
                                openWorldHint=False),
)
@safe_tool
def create_trip(
    budget_rupees: Annotated[float, Field(description="Total trip budget in rupees, e.g. 60000.")],
    travellers: Annotated[int, Field(description="Number of people travelling, 1 to 9.")] = 1,
    home_city: Annotated[str | None, Field(description="Optional city the trip starts from.")] = None,
    label: Annotated[str | None, Field(description="Optional short name for the trip.")] = None,
    preferences: Annotated[
        str | None, Field(description="Optional free-text preferences, up to 500 characters.")
    ] = None,
) -> dict[str, Any]:
    from receipts.domain import trips

    ratelimit.check(create=True)
    receipt_id = _in_session(lambda s: {"rid": trips.create(
        s, budget_rupees=budget_rupees, travellers=travellers, home_city=home_city,
        label=label, preferences=preferences, now=_now())})["rid"]

    def read_back(s: Any) -> dict[str, Any]:
        from receipts.domain.ledger import totals
        from receipts.domain.receipt_text import receipt_text
        from receipts.models import Receipt

        r = s.get(Receipt, receipt_id)
        tot = totals(s, r.trip_id)
        return {
            "ok": True,
            "trip_id": r.trip_id,
            "message": (f"Trip created with a budget of {tot.display()['budget']} for "
                        f"{r.payload['trip']['preferences']['travellers']} traveller(s)."),
            "receipt": {"receipt_id": r.id, "seq": r.seq, "hash": r.hash,
                        "read_back": "Re-read from the database after commit."},
            "receipt_text": receipt_text(s, r.id),
            "next_step": (f"Show the user the full trip_id, {r.trip_id}, and tell them it is "
                          "the key to resume this trip in any chat, so they should keep it "
                          "private and save it. Receipts show only a shortened id, so this is "
                          "the one place it appears in full. Then show receipt_text to the "
                          "user as the receipt. Search with search_flights, search_stays or "
                          "search_activities, then book with book_item(trip_id, quote_id)."),
            "changed": "Created the trip.",
            "trip_total": tot.display()["trip_total"],
            "remaining_budget": tot.display()["remaining_budget"],
        }

    return _in_session(read_back)


@mcp.tool(
    description=(
        "Book one search result into a trip, in two steps. Step 1: call it with trip_id and "
        "quote_id (from search_flights, search_stays or search_activities, valid 15 minutes). "
        "It books nothing: it returns status 'awaiting_confirmation', the details (what, when, "
        "price, trip total after), the cancellation terms (free_cancellation_until, "
        "refund_if_cancelled_now, the 60-minute regret window) and a single-use "
        "confirmation_id that expires in 15 minutes. Show the user the details and terms, "
        "point out anything that differs from what they asked (date, time, city, number of "
        "people, price; traveller_warning flags a different number of people than the trip "
        "has), and ask for a clear yes. If the reply has a warning (it starts within 48 hours, "
        "so after the first 60 minutes cancelling refunds only part of the price), say the "
        "warning to the "
        "user before asking for the yes. Step 2: only after the user says yes, call "
        "book_item again with the same trip_id and quote_id plus the confirmation_id. That "
        "books it and returns the booking, the cancellation terms and a receipt re-read from "
        "the database after commit, which records when the terms were shown and that the "
        "booking was confirmed. Never call step 2 without the user's yes. Several "
        "confirmations can be open at once (for example a flight and a hotel the user agreed "
        "to together); each stays valid unless its quote expires, its price or terms change, "
        "the item sells out, or it was already used. The budget is checked again at booking "
        "with the trip total at that moment. Safe to retry: repeating step 2, or booking a quote this trip already holds, "
        "returns the original receipt with duplicate: true and charges nothing. After booking, "
        "tell the user the cancellation terms and the receipt_id and its receipt number "
        "(receipt_line has the sentence), show receipt_text to the user as the receipt, and offer "
        "verify_receipt. Replies end with changed, trip_total and remaining_budget. A booking "
        "that goes over budget still goes through and budget_warning says by how much; tell "
        "the user before they say yes. Fails with ok: false and a plain reason if the trip, "
        "quote or confirmation is unknown or expired, the price or terms changed, the item sold out, or the "
        "trip already has that item. To change or cancel a booking, use "
        "preview_change instead."
    ),
    annotations=WRITE,
)
@safe_tool
def book_item(
    trip_id: TripArg,
    quote_id: Annotated[str, Field(description="The quote_id of the option to book, e.g. 'q_Xy1...'.")],
    confirmation_id: Annotated[str | None, Field(description=(
        "Leave out on the first call. After the user says yes to the details and terms from "
        "the first call, pass its confirmation_id ('cf_...') to book."))] = None,
) -> dict[str, Any]:
    from receipts.domain import booking

    ratelimit.check(trip_id=trip_id, write=True)
    if not confirmation_id:  # step 1 (D40): details, terms and a confirmation_id only
        first = _in_session(lambda s: booking.request_confirmation(
            s, trip_id=trip_id, quote_id=quote_id, now=_now()))
        if "duplicate_receipt_id" not in first:
            return first
        return _in_session(lambda s: booking.reply(s, first["duplicate_receipt_id"], True))
    receipt_id, duplicate = _in_session(lambda s: booking.book(
        s, trip_id=trip_id, quote_id=quote_id, confirmation_id=confirmation_id, now=_now()))
    try:
        return _in_session(lambda s: booking.reply(s, receipt_id, duplicate))
    except Exception:
        logging.getLogger("receipts").exception("read-back failed for %s", receipt_id)
        return {
            "ok": False,
            "error": (f"The booking was saved with receipt {receipt_id}, but reading it back "
                      "failed. Do not book it again."),
            "alternatives": [f"Call verify_receipt with receipt_id {receipt_id}",
                             "Call get_trip_summary to see the booking"],
        }


def _approve_tool(trip_id: str, preview_id: str | None, action: str) -> dict[str, Any]:
    from receipts.domain import changes

    ratelimit.check(trip_id=trip_id, write=True)
    receipt_id, duplicate = _in_session(lambda s: changes.approve(
        s, trip_id=trip_id, preview_id=preview_id, action=action, now=_now()))
    try:
        return _in_session(lambda s: changes.reply(s, receipt_id, duplicate))
    except Exception:
        logging.getLogger("receipts").exception("read-back failed for %s", receipt_id)
        return {
            "ok": False,
            "error": (f"The {action} was saved with receipt {receipt_id}, but reading it back "
                      "failed. Do not approve it again."),
            "alternatives": [f"Call verify_receipt with receipt_id {receipt_id}",
                             "Call get_trip_summary to see the trip"],
        }


@mcp.tool(
    description=(
        "Dry run of a change or cancellation, also used to repair a disrupted booking from "
        "find_repairs. Writes nothing to the trip. Arguments: trip_id, "
        "booking_id (from get_trip_summary), action ('change' or 'cancel'), and for a change "
        "new_quote_id (from a fresh search for the replacement, same kind: flight for flight, "
        "stay for stay). Returns a preview_id plus exactly what would happen: the refund under "
        "the sample-data policy (full refund 48+ hours before start, 50% within 48 hours, none "
        "after start; a provider disruption or a delay of 3 hours or more refunds in full, "
        "and refund_basis says which rule applied), any new charge, the net amount, the trip total and budget afterwards, "
        "and any items that depend on this booking. Show all of this to the user and get a "
        "clear yes before calling change_booking or cancel_booking with the preview_id. The "
        "preview expires after 15 minutes and stops working if anything else on the trip "
        "changes first. Invalid input returns ok: false with a plain reason."
    ),
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False,
                                openWorldHint=False),
)
@safe_tool
def preview_change(
    trip_id: TripArg,
    booking_id: Annotated[str, Field(description="The booking to change or cancel, e.g. 'bk_Ab1...'.")],
    action: Annotated[str, Field(description="'change' or 'cancel'.")],
    new_quote_id: Annotated[
        str | None, Field(description="For a change: the quote_id of the replacement option.")
    ] = None,
) -> dict[str, Any]:
    from receipts.domain import changes

    ratelimit.check(trip_id=trip_id)
    return _in_session(lambda s: changes.preview(
        s, trip_id=trip_id, booking_id=booking_id, action=action, new_quote_id=new_quote_id,
        now=_now()))


@mcp.tool(
    description=(
        "Apply a previewed change, after the user has seen the preview and said yes. Arguments: "
        "trip_id and preview_id (from preview_change with action 'change'). Without a "
        "preview_id it refuses and tells you to run preview_change first. Applies exactly the "
        "amounts in the preview: refunds the old booking, charges the new one, moves the seats "
        "or rooms, and returns a receipt re-read from the database. Safe to retry: a preview "
        "can only be used once, and repeating it returns the original receipt with "
        "duplicate: true. A preview made before another change to the trip is rejected as out "
        "of date. Always show receipt_text to the user as the receipt, tell them the receipt_id, "
        "its receipt number and the net amount, and offer verify_receipt. Fails with ok: false and a plain reason."
    ),
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True,
                                openWorldHint=False),  # C17: it replaces a booking and moves money
)
@safe_tool
def change_booking(
    trip_id: TripArg,
    preview_id: Annotated[
        str | None, Field(description="The preview_id from preview_change, e.g. 'pv_Qr7...'.")
    ] = None,
) -> dict[str, Any]:
    return _approve_tool(trip_id, preview_id, "change")


@mcp.tool(
    description=(
        "Cancel a booking, after the user has seen the preview and said yes. Arguments: trip_id "
        "and preview_id (from preview_change with action 'cancel'). Without a preview_id it "
        "refuses and tells you to run preview_change first. Refunds exactly the amount in the "
        "preview under the sample-data policy, frees the seats or rooms, and returns a receipt "
        "re-read from the database. Items that depended on the booking are not cancelled; "
        "dependents_warning lists them. Safe to retry: repeating the same preview returns the "
        "original receipt with duplicate: true. Always show receipt_text to the user as the "
        "receipt, tell them the receipt_id, its receipt number and the refund, and offer "
        "verify_receipt. Fails with ok: false and a "
        "plain reason."
    ),
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True,
                                openWorldHint=False),
)
@safe_tool
def cancel_booking(
    trip_id: TripArg,
    preview_id: Annotated[
        str | None, Field(description="The preview_id from preview_change, e.g. 'pv_Qr7...'.")
    ] = None,
) -> dict[str, Any]:
    return _approve_tool(trip_id, preview_id, "cancel")


@mcp.tool(
    description=(
        "Reset exactly one trip, given by trip_id, to empty so a test can start fresh. "
        "Argument: trip_id (exactly one, from create_trip). Removes that trip's bookings, "
        "receipts, ledger entries and previews, gives their seats and rooms back, keeps the "
        "budget and preferences, and starts a new receipt chain at receipt #1. Reset is a demo-only tool: the old receipts "
        "are deleted and can no longer be verified, and the reset itself is recorded as "
        "receipt #1 of the new chain, which stores the old chain's length and last hash. Show "
        "receipt_text to the user as the receipt. It never touches any other trip. There is no way to reset all trips from here: no tool, option or mode "
        "does that, and other people's trips cannot be cleared. If the user asks to reset "
        "everything, reset only the current trip and tell them that only this trip was reset. "
        "Anything that is not a single valid trip_id (such as 'all') is refused. Use it only "
        "when the user asks to reset or start over."
    ),
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True,
                                openWorldHint=False),
)
@safe_tool
def reset_demo_data(trip_id: TripArg) -> dict[str, Any]:
    from receipts.domain import reset

    ratelimit.check(trip_id=trip_id if isinstance(trip_id, str) else None, write=True)
    receipt_id, counts = _in_session(lambda s: reset.reset(s, trip_id, _now()))
    return _in_session(lambda s: reset.reply(s, receipt_id, counts))


@mcp.tool(
    description=(
        "DEMO TOOL: simulates a provider disruption on one booking of this trip only. Real "
        "inventory and other trips are not affected. Use it only when the user asks to test or "
        "break their trip. It is demo-only: the disruption is simulated, and any refunds that "
        "follow from it are sample-data refunds for the demo, not real money. Arguments: trip_id, "
        "booking_id (from get_trip_summary) and kind: 'flight_cancelled', 'flight_delayed' (with "
        "delay_hours, 1 to 24), 'stay_unavailable' or 'activity_closed'; the kind must match the "
        "booking. No money moves. The booking is marked disrupted (a delay only shifts its times "
        "on this trip), the items that depend on it are checked, and the disruption is recorded "
        "as a receipt in the trip's chain. Show receipt_text to the user as the receipt, in "
        "full, including the last lines (hash, previous hash, re-read time and the "
        "verify_receipt line), and give the page link. Then call find_repairs. Breaking the same "
        "booking the same way again returns the original receipt with duplicate: true. Fails "
        "with ok: false and a plain reason."
    ),
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True,
                                openWorldHint=False),
)
@safe_tool
def break_my_trip(
    trip_id: TripArg,
    booking_id: Annotated[str, Field(description="The booking to disrupt, e.g. 'bk_Ab1...'.")],
    kind: Annotated[str, Field(description="'flight_cancelled', 'flight_delayed', "
                                           "'stay_unavailable' or 'activity_closed'.")],
    delay_hours: Annotated[
        int | None, Field(description="Only for flight_delayed: hours of delay, 1 to 24.")
    ] = None,
) -> dict[str, Any]:
    from receipts.domain import disruptions

    ratelimit.check(trip_id=trip_id, write=True)
    receipt_id, duplicate = _in_session(lambda s: disruptions.break_trip(
        s, trip_id=trip_id, booking_id=booking_id, kind=kind, delay_hours=delay_hours,
        now=_now()))
    try:
        return _in_session(lambda s: disruptions.break_reply(s, receipt_id, duplicate))
    except Exception:
        logging.getLogger("receipts").exception("read-back failed for %s", receipt_id)
        return {
            "ok": False,
            "error": (f"The disruption was saved with receipt {receipt_id}, but reading it back "
                      "failed. Do not break it again."),
            "alternatives": [f"Call verify_receipt with receipt_id {receipt_id}",
                             "Call find_repairs(trip_id) to see the repair options"],
        }


@mcp.tool(
    description=(
        "List what a disruption broke and how to repair it. Argument: trip_id. Returns the open "
        "disruptions and repairs: the steps in repair order (the disrupted item first, then "
        "stays, then activities), each with why it is at risk, the refund that applies, up to 3 "
        "real options from sample-data inventory (quote_id, price, refund_back, net_cost, "
        "trip_total_after, remaining_budget_after, fits_budget), a cancel-only option and the "
        "exact preview_change call. The options are real and quoted for 15 minutes. Repair in "
        "the order given: preview_change, show the preview, then change_booking or "
        "cancel_booking after a clear yes. Call find_repairs again after each repair. If "
        "repairable is false, tell the user why (reasons) and what they could change "
        "(what_could_change). Never suggest an option that isn't listed. find_repairs writes "
        "only quotes: it never closes or accepts a disruption; only an approved repair does. A "
        "delay with nothing at risk shows as 'no action needed'."
    ),
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False,
                                openWorldHint=False),
)
@safe_tool
def find_repairs(trip_id: TripArg) -> dict[str, Any]:
    from receipts.domain import disruptions

    ratelimit.check(trip_id=trip_id)
    return _timed(lambda s: disruptions.find_repairs(s, trip_id, _now()))


@mcp.tool(
    description=(
        "Show a trip: every booked item with its status, price, booking_id and receipt_id, "
        "plus budget, spent, refunded, trip_total and remaining_budget (worked out from the "
        "ledger), and whether the receipt chain is intact. Argument: trip_id. Use it whenever "
        "the user asks what is booked or how much is left. Each active booking has "
        "cancellation: free_cancellation_until, refund_if_cancelled_now, its basis and the "
        "regret window, as they stand now. Also lists open_disruptions from "
        "break_my_trip; for those, call find_repairs."
    ),
    annotations=READ_ONLY,
)
@safe_tool
def get_trip_summary(trip_id: TripArg) -> dict[str, Any]:
    from receipts.domain import trips

    ratelimit.check(trip_id=trip_id)
    return _in_session(lambda s: trips.summary(s, trip_id, _now()))


@mcp.tool(
    description=(
        "List a trip's full audit trail: every receipt in order (seq, receipt_id, action, hash, "
        "prev_hash) and every ledger entry (charge or refund, amount, booking_id), with totals "
        "and a one-line check that charges minus refunds equals the trip total. Argument: "
        "trip_id. Use it when the user wants to audit the money. The same data is available as "
        "the resource trip://{trip_id}/ledger."
    ),
    annotations=READ_ONLY,
)
@safe_tool
def get_ledger(trip_id: TripArg) -> dict[str, Any]:
    from receipts.domain import trips

    ratelimit.check(trip_id=trip_id)
    return _in_session(lambda s: trips.ledger(s, trip_id))


@mcp.tool(
    description=(
        "Compare 2 to 5 options of one kind (flights, stays or activities) and say which to "
        "take, with the reason. Use it after a search when the user asks which option to pick, "
        "and always give them the reason. Arguments: trip_id; quote_ids (2 to 5 quote_ids of "
        "the same kind, from a recent search, still within their 15 minutes); optional priority: "
        "'balanced' (default), 'cheapest', 'earliest' or 'best_rated'. Returns every option "
        "ranked with a score from 0 to 100 and its breakdown (price, time of arrival or start, "
        "rating where it exists, fit to the trip's remaining budget), best, runner_up, "
        "runner_up_wins_if (a sentence from the real figures, e.g. 'if you can spend ₹2,000 "
        "more') and explanation: one plain paragraph to read to the user as it is. Flags a flight "
        "landing between 00:00 and 06:00 (late check-in needed) and any option over the "
        "remaining budget. Unless the priority is 'cheapest', such a flight is not the best pick "
        "when an option without a late arrival fits the budget and costs at most 30% more; the "
        "explanation then gives the real price gap. It only reads: it books, holds and changes nothing. To book the "
        "choice, call book_item. Fails with ok: false and a plain reason for an unknown trip, an "
        "unknown or expired quote (search again), options of different kinds, a quote_id listed "
        "twice, or fewer than 2 or more than 5 quote_ids."
    ),
    annotations=READ_ONLY,
)
@safe_tool
def compare_options(
    trip_id: TripArg,
    quote_ids: Annotated[list[str], Field(
        description="2 to 5 quote_ids of the same kind from a recent search.")],
    priority: Annotated[str, Field(
        description="'balanced' (default), 'cheapest', 'earliest' or 'best_rated'.")] = "balanced",
) -> dict[str, Any]:
    from receipts.domain import compare

    ratelimit.check(trip_id=trip_id)
    return _timed(lambda s: compare.compare(s, trip_id=trip_id, quote_ids=quote_ids,
                                            priority=priority, now=_now()))


@mcp.tool(
    description=(
        "Split a trip's net spend between people. Use it when the user asks who owes what. "
        "Arguments: trip_id; people: the number of people (2 to 9) or a list of 2 to 9 short "
        "names (up to 40 characters each); optional shares: one positive weight per person in "
        "the same order, e.g. [2, 1, 1] for a double share (default: equal). The net spend is "
        "read from the ledger: charges minus refunds. Returns each person's share, which add up "
        "exactly to the net (rupees left over by rounding go to the largest remainders), a "
        "per-item breakdown, and a check line. It only reads: nothing is paid or charged, and "
        "names are not stored. Fails with ok: false and a plain reason for an unknown trip or "
        "invalid people or shares."
    ),
    annotations=READ_ONLY,
)
@safe_tool
def split_costs(
    trip_id: TripArg,
    people: Annotated[list[str] | int, Field(
        description="How many people (2 to 9), or their short names as a list.")],
    shares: Annotated[list[float] | None, Field(
        description="Optional weights, one per person, e.g. [2, 1, 1]. Default: equal.")] = None,
) -> dict[str, Any]:
    from receipts.domain import costs

    ratelimit.check(trip_id=trip_id)
    return _in_session(lambda s: costs.split(s, trip_id=trip_id, people=people, shares=shares))


@mcp.resource("trip://{trip_id}/ledger", name="trip_ledger", mime_type="application/json",
              description="Receipts and ledger entries for one trip (same as get_ledger).")
def ledger_resource(trip_id: str) -> str:
    import json

    return json.dumps(get_ledger(trip_id), ensure_ascii=False)


@mcp.tool(
    description=(
        "Show a receipt in readable form, to give the user as their receipt. Argument: "
        "receipt_id (from any write, or get_ledger). Returns receipt_text: the trip, the "
        "receipt number in the trip's chain, the action, the time in IST, what was booked, "
        "changed or cancelled with dates and booking ids, charge, refund and net, the trip "
        "total afterwards, the refund policy when relevant, the hash and previous hash, and "
        "when it was re-read from the database. It is rebuilt from the database on every call "
        "and starts with a warning if the receipt no longer checks out. Also returns page, a "
        "read-only web link to the same text. Show receipt_text to the user as it is. To prove "
        "it in detail, call verify_receipt. An unknown receipt_id returns ok: false."
    ),
    annotations=READ_ONLY,
)
@safe_tool
def get_receipt(
    receipt_id: Annotated[str, Field(description="The receipt_id to show, e.g. 'rc_Qw9...'.")],
) -> dict[str, Any]:
    from receipts.domain import receipts as rc
    from receipts.domain.receipt_text import receipt_text

    ratelimit.check()

    def build(s: Any) -> dict[str, Any]:
        text = receipt_text(s, receipt_id)
        rid = receipt_id.strip()
        return {
            "ok": True,
            "receipt_id": rid,
            "valid": rc.verify(s, rid)["valid"],
            "receipt_text": text,
            "page": receipt_page_url(rid),
            "next_step": (f"Show receipt_text to the user as the receipt. For a detailed proof, "
                          f"call verify_receipt(\"{rid}\")."),
        }

    return _in_session(build)


@mcp.tool(
    description=(
        "Prove a receipt is genuine. Argument: receipt_id (from create_trip or book_item). "
        "Re-reads the database and checks that (1) the receipt still matches its hash, (2) the "
        "chain of receipts for its trip links correctly from the start up to it, and (3) the "
        "ledger entries and booking it records still match the database. Returns valid: true "
        "or false, a plain summary, and each check with its result. An unknown receipt_id "
        "returns ok: false."
    ),
    annotations=READ_ONLY,
)
@safe_tool
def verify_receipt(
    receipt_id: Annotated[str, Field(description="The receipt_id to check, e.g. 'rc_Qw9...'.")],
) -> dict[str, Any]:
    from receipts.domain import receipts as rc

    ratelimit.check()
    return _in_session(lambda s: rc.verify(s, receipt_id))


@mcp.custom_route("/receipt/{receipt_id}", methods=["GET"])
async def receipt_page(request: Request) -> PlainTextResponse:
    """Read-only, no login: the same text as get_receipt (D30). Receipt ids are unguessable."""
    from receipts.domain.receipt_text import receipt_text
    from receipts.errors import DomainError

    rid = request.path_params.get("receipt_id", "")
    headers = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow"}

    def build() -> tuple[int, str]:
        try:
            ratelimit.check()
            return 200, _in_session(lambda s: {"t": receipt_text(s, rid)})["t"]
        except DomainError as e:
            lines = [e.message, ""] + [f"- {a}" for a in e.alternatives]
            return 404, "\n".join(lines)

    status, body = await anyio.to_thread.run_sync(build)
    return PlainTextResponse(body + "\n", status_code=status, headers=headers)


@mcp.custom_route("/health", methods=["GET"])
async def health(_: Request) -> JSONResponse:
    # Cheap keep-alive target (D1): no database access.
    return JSONResponse({"status": "ok", "version": __version__})


def warm_up() -> bool:
    """Open the DB pool and compile the search queries before the first real call.

    Without this the first search after a deploy or restart took ~1.8 s on Render
    (connection setup, dialect initialisation, query compilation); warm calls take ~10 ms.
    Everything runs in a transaction that is rolled back, so no quotes are kept.
    """
    from sqlalchemy.orm import Session

    from receipts.db import get_engine

    started = time.perf_counter()
    try:
        engine = get_engine()
        day = max(_now().date() + timedelta(days=1), WINDOW_START)
        d1, d2 = day.isoformat(), (day + timedelta(days=1)).isoformat()
        with engine.connect() as conn, Session(bind=conn) as s:
            search.search_flights(s, origin="DEL", destination="BOM", date=d1, passengers=1,
                                  max_price_rupees=None, sort_by="price", limit=1, now=_now())
            search.search_stays(s, city="GOI", check_in=d1, check_out=d2, guests=1,
                                max_price_per_night_rupees=None, min_rating=None,
                                sort_by="price", limit=1, now=_now())
            search.search_activities(s, city="JAI", date=d1, participants=1, category=None,
                                     max_price_rupees=None, sort_by="time", limit=1, now=_now())
            s.rollback()
        logging.getLogger("receipts").info("warm-up done in %.0f ms",
                                           (time.perf_counter() - started) * 1000)
        return True
    except Exception:  # never block startup on warm-up
        logging.getLogger("receipts").exception("warm-up failed; continuing")
        return False


# host="0.0.0.0" keeps the SDK from enabling localhost-only Host checks: this is a
# public, no-auth endpoint (D6, D11).
app = mcp.streamable_http_app(
    streamable_http_path="/mcp",
    stateless_http=True,
    json_response=True,
    host="0.0.0.0",
)

_sdk_lifespan = app.router.lifespan_context


@asynccontextmanager
async def _lifespan(a: Any) -> AsyncIterator[Any]:
    if os.environ.get("DATABASE_URL"):
        await anyio.to_thread.run_sync(warm_up)
    async with _sdk_lifespan(a) as state:
        yield state


app.router.lifespan_context = _lifespan

class NoGetStream:
    """A3: this server is stateless (D11) and never sends server-initiated messages, so a
    GET /mcp stream would stay open doing nothing. The spec lets a server answer 405."""

    def __init__(self, app: Any):
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if (scope.get("type") == "http" and scope.get("method") == "GET"
                and scope.get("path", "").rstrip("/") == "/mcp"):
            await PlainTextResponse(
                "This MCP endpoint is stateless: send JSON-RPC requests with POST.",
                status_code=405, headers={"Allow": "POST"})(scope, receive, send)
            return
        await self.app(scope, receive, send)


# Outermost: remember each caller's address for the rate limits (D27).
starlette_app = app
app = ratelimit.ClientIPMiddleware(NoGetStream(starlette_app))
