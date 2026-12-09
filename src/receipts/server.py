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

from receipts import __version__, brief, ratelimit
from receipts.config import IST, WINDOW_START, receipt_page_url
from receipts.domain import mailer, search
from receipts.domain.cities import coverage_text
from receipts.domain.formatting import window_text
from receipts.errors import plain_validation_error, safe_tool

logging.basicConfig(level=logging.INFO)

# D50: the instructions are short and say how to answer, because every word here and in
# the tool descriptions is read by the assistant on every turn.
INSTRUCTIONS = f"""\
Receipts, Not Promises: plan, book, change and cancel trips by chat, with a verifiable receipt
for every booking. All inventory is SAMPLE DATA (synthetic flights, trains, buses, cabs, stays
and activities): never present a booking as a real reservation. Cities: {coverage_text()}.
Dates: {window_text()}. Stays include hotels, resorts, villas, apartments, hostels and homestays.
Ground: search_trains, search_buses, search_cabs (intercity or local); compare_modes_route puts
flight, train, bus and cab for one route in one table. They book like flights.
Prices are charged in Indian rupees (US$/€/£ figures are indicative only); times are local
to each city. City and attraction names are real places; prices and availability are not.
Flow: create_trip -> plan_trip (one call: flights, stays, activities, transfers, packages) or
search_flights / search_stays / search_activities / search_transfers -> book_trip (several
items, one preview) or book_item (one item); step 1 returns details, terms and confirmation
ids -> the user says yes -> call again with them. Never book without that yes. Change or
cancel one item: preview_change, then change_booking or cancel_booking after a yes; the whole
trip: cancel_trip. get_itinerary shows the trip day by day. compare_options and split_costs
only read. Demo: break_my_trip simulates a disruption, find_repairs lists real fixes and a
recommended plan. reset_demo_data resets one trip only: never offer a system-wide reset.
Emails: set_contact_email (with consent), resend_confirmation.
How to answer: be brief. Show each reply's `summary` as it is (tables and short lines), add
nothing it already says, and ask at most ONE follow-up question. After any booking, change or
cancellation, end with the Receipts block from the reply, one link per line. Keep everything
else short. Give at most 5 options
unless asked. No hashes, policy text or technical detail unless asked. When ok is false, give
the error in one line and offer its alternatives. For every audit detail, pass detail='full'
or use get_receipt, get_ledger and verify_receipt."""

READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=False)


def _compact_text(result: Any) -> Any:
    """D50: the SDK sends each reply twice, as structured content and as indented JSON text.
    Clients that read only the text get the same JSON without indentation, which roughly
    halves what the assistant has to read."""
    import json

    from mcp_types import TextContent

    structured = getattr(result, "structured_content", None)
    content = getattr(result, "content", None)
    if structured is None or not content or len(content) != 1 or \
            not isinstance(content[0], TextContent):
        return result
    content[0] = TextContent(type="text", text=json.dumps(
        structured, ensure_ascii=False, separators=(",", ":"), default=str))
    return result


class ReceiptsServer(MCPServer):
    """B7: arguments of the wrong type, null or missing get the same plain ok: false result
    as every other mistake, instead of the SDK's raw validation text."""

    async def call_tool(self, name: str, arguments: dict[str, Any], context: Any = None) -> Any:
        try:
            return _compact_text(await super().call_tool(name, arguments, context))
        except ToolError as e:
            tool = self._tool_manager.get_tool(name)
            if tool is None or not isinstance(e.__cause__, ValidationError):
                raise
            return _compact_text(tool.fn_metadata.convert_result(plain_validation_error(
                name, tool.parameters, e.__cause__.errors(include_url=False))))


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
    description="Check the travel server is up. No input. Returns its version and time (IST).",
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
    "Each option has a quote_id (its price holds 15 minutes) and free_cancellation_until and "
    "refund_if_cancelled_now if booked now. To book: book_item(trip_id, quote_id); it books "
    "only after the user says yes. Nothing found: ok: true, count 0 and alternatives. Bad "
    "input: ok: false with the reason."
)
CityArg = Annotated[str, Field(description="City name or airport code, e.g. 'Mumbai', 'BOM' or 'Bombay'.")]
DateArg = Annotated[str, Field(description="Date as YYYY-MM-DD, e.g. '2026-12-18'.")]
LimitArg = Annotated[int, Field(description="How many options to return, 1 to 20. Default 5.")]
DetailArg = Annotated[str, Field(description=(
    "'brief' (default): the essentials and a short summary. 'full': every audit field."))]


@mcp.tool(
    description=(
        "Find one-way flights between two cities on one date (call once per leg). Returns up to "
        "`limit` options (default 5), cheapest first, with local departure and arrival times "
        "and seats left. " + SEARCH_TERMS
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
    limit: LimitArg = 5,
    detail: DetailArg = "brief",
) -> dict[str, Any]:
    ratelimit.check()
    return brief.shape("search_flights", _timed(lambda s: search.search_flights(
        s, origin=origin, destination=destination, date=date, passengers=passengers,
        max_price_rupees=max_price_rupees, sort_by=sort_by, limit=limit, now=_now(),
    )), detail)


@mcp.tool(
    description=(
        "Find somewhere to stay in one city from check_in to check_out (the morning they "
        "leave): hotels, resorts, villas, apartments, hostels and homestays, optionally "
        "filtered by property_type and amenities. Only places free on every night are "
        "returned, with rating, price per night and total. " + SEARCH_TERMS
    ),
    annotations=READ_ONLY,
)
@safe_tool
def search_stays(
    city: CityArg,
    check_in: Annotated[str, Field(description="First night, YYYY-MM-DD.")],
    check_out: Annotated[str, Field(description="Departure morning, YYYY-MM-DD; must be after check_in.")],
    guests: Annotated[int, Field(description="Number of guests, 1 to 8. Units are sized per property (a room sleeps 2, a villa 6, a dorm bed 1).")] = 2,
    max_price_per_night_rupees: Annotated[
        float | None, Field(description="Optional highest average price per room per night, in rupees.")
    ] = None,
    min_rating: Annotated[float | None, Field(description="Optional lowest rating, 1 to 5.")] = None,
    sort_by: Annotated[str, Field(description="'price' (cheapest first) or 'rating' (best first).")] = "price",
    limit: LimitArg = 5,
    detail: DetailArg = "brief",
    property_type: Annotated[str | None, Field(description=(
        "Optional: hotel, resort, villa, apartment, hostel or homestay."))] = None,
    amenities: Annotated[list[str] | None, Field(description=(
        "Optional: all of these, e.g. ['pool', 'kitchen', 'breakfast']."))] = None,
    trip_id: Annotated[str | None, Field(description=(
        "Optional, for CHANGING a stay on this trip: rooms the trip already holds count as "
        "free, so the same hotel shows up for new, overlapping dates."))] = None,
) -> dict[str, Any]:
    ratelimit.check()
    return brief.shape("search_stays", _timed(lambda s: search.search_stays(
        s, city=city, check_in=check_in, check_out=check_out, guests=guests,
        max_price_per_night_rupees=max_price_per_night_rupees, min_rating=min_rating,
        sort_by=sort_by, limit=limit, now=_now(), property_type=property_type,
        amenities=amenities, trip_id=trip_id,
    )), detail)


@mcp.tool(
    description=(
        "Find activities and tours in one city on one date, optionally by category (food, "
        "heritage, culture, nature, adventure or shopping) or max price per person. Many "
        "cities have tours of real landmarks; times, prices and availability are sample data. "
        "Airport transfers: "
        "search_transfers. " + SEARCH_TERMS
    ),
    annotations=READ_ONLY,
)
@safe_tool
def search_activities(
    city: CityArg,
    date: DateArg,
    participants: Annotated[int, Field(description="Number of people, 1 to 12.")] = 1,
    category: Annotated[
        str | None, Field(description="Optional: food, heritage, culture, nature, adventure or shopping.")
    ] = None,
    max_price_rupees: Annotated[
        float | None, Field(description="Optional highest price per person, in rupees.")
    ] = None,
    sort_by: Annotated[str, Field(description="'time' (earliest first), 'price' or 'rating'.")] = "time",
    limit: LimitArg = 5,
    detail: DetailArg = "brief",
) -> dict[str, Any]:
    ratelimit.check()
    return brief.shape("search_activities", _timed(lambda s: search.search_activities(
        s, city=city, date=date, participants=participants, category=category,
        max_price_rupees=max_price_rupees, sort_by=sort_by, limit=limit, now=_now(),
    )), detail)


@mcp.tool(
    description=(
        "Find airport transfers in one city on one date, in either direction: shared shuttles "
        "(priced per traveller) and private cars (priced per car, up to 3 travellers). Use "
        "direction and after (the landing time) to match a flight. They book, change and "
        "cancel like activities. " + SEARCH_TERMS
    ),
    annotations=READ_ONLY,
)
@safe_tool
def search_transfers(
    city: CityArg,
    date: DateArg,
    passengers: Annotated[int, Field(description="Number of travellers, 1 to 12.")] = 1,
    direction: Annotated[str | None, Field(description=(
        "'to_city' (airport to the city, after landing) or 'to_airport' (city to the airport, "
        "before a flight). Leave out for both."))] = None,
    after: Annotated[str | None, Field(description=(
        "Optional local time HH:MM, e.g. the flight's landing time '14:30'."))] = None,
    sort_by: Annotated[str, Field(description="'time' (earliest first) or 'price'.")] = "time",
    limit: LimitArg = 5,
    detail: DetailArg = "brief",
) -> dict[str, Any]:
    ratelimit.check()
    return brief.shape("search_transfers", _timed(lambda s: search.search_activities(
        s, city=city, date=date, participants=passengers, category="transfer",
        max_price_rupees=None, sort_by=sort_by, limit=limit, now=_now(),
        direction=direction, after=after,
    )), detail)


PassengersArg = Annotated[int, Field(description="Number of travellers, 1 to 9.")]
GroundSortArg = Annotated[str, Field(description=(
    "'price' (cheapest first), 'departure' (earliest first) or 'duration' (quickest first)."))]


@mcp.tool(
    description=(
        "Find trains between two cities in the same country on one date. India: classes SL, "
        "3AC, 2AC, 1AC (price per person, berths left per class); elsewhere STD or FIRST. Each "
        "option is one train in one class, with local departure and arrival times. Books, "
        "changes and cancels like a flight. " + SEARCH_TERMS
    ),
    annotations=READ_ONLY,
)
@safe_tool
def search_trains(
    origin: CityArg,
    destination: CityArg,
    date: DateArg,
    passengers: PassengersArg = 1,
    travel_class: Annotated[str | None, Field(description=(
        "Optional: SL, 3AC, 2AC or 1AC (India); STD or FIRST elsewhere."))] = None,
    max_price_rupees: Annotated[
        float | None, Field(description="Optional highest fare per person, in rupees.")
    ] = None,
    sort_by: GroundSortArg = "price",
    limit: LimitArg = 5,
    detail: DetailArg = "brief",
) -> dict[str, Any]:
    ratelimit.check()
    return brief.shape("search_trains", _timed(lambda s: search.search_trains(
        s, origin=origin, destination=destination, date=date, passengers=passengers,
        travel_class=travel_class, max_price_rupees=max_price_rupees, sort_by=sort_by,
        limit=limit, now=_now(),
    )), detail)


@mcp.tool(
    description=(
        "Find intercity buses between two cities in the same country on one date (up to about "
        "1,500 km): AC sleeper, AC seater or non-AC seater, price per person, mostly evening "
        "departures. " + SEARCH_TERMS
    ),
    annotations=READ_ONLY,
)
@safe_tool
def search_buses(
    origin: CityArg,
    destination: CityArg,
    date: DateArg,
    passengers: PassengersArg = 1,
    max_price_rupees: Annotated[
        float | None, Field(description="Optional highest fare per person, in rupees.")
    ] = None,
    sort_by: GroundSortArg = "price",
    limit: LimitArg = 5,
    detail: DetailArg = "brief",
) -> dict[str, Any]:
    ratelimit.check()
    return brief.shape("search_buses", _timed(lambda s: search.search_buses(
        s, origin=origin, destination=destination, date=date, passengers=passengers,
        max_price_rupees=max_price_rupees, sort_by=sort_by, limit=limit, now=_now(),
    )), detail)


@mcp.tool(
    description=(
        "Find cabs, priced per car (sedan up to 4 travellers, SUV up to 6). kind='intercity' "
        "(default): origin to destination in the same country, door to door. "
        "kind='local_ride': a ride within one city (city). kind='local_rental': a car with "
        "driver for 4 or 8 hours in one city. " + SEARCH_TERMS
    ),
    annotations=READ_ONLY,
)
@safe_tool
def search_cabs(
    date: DateArg,
    origin: Annotated[str | None, Field(description="For intercity: the start city.")] = None,
    destination: Annotated[str | None, Field(description="For intercity: the end city.")] = None,
    city: Annotated[str | None, Field(description="For local_ride or local_rental: the city.")] = None,
    passengers: Annotated[int, Field(description="Number of travellers, 1 to 12.")] = 1,
    kind: Annotated[str, Field(description="'intercity', 'local_ride' or 'local_rental'.")] = "intercity",
    hours: Annotated[int | None, Field(description="Only for local_rental: 4 or 8.")] = None,
    sort_by: Annotated[str, Field(description="'price' (cheapest first) or 'departure'.")] = "price",
    limit: LimitArg = 5,
    detail: DetailArg = "brief",
) -> dict[str, Any]:
    ratelimit.check()
    return brief.shape("search_cabs", _timed(lambda s: search.search_cabs(
        s, city=city, origin=origin, destination=destination, date=date,
        passengers=passengers, kind=kind, hours=hours, sort_by=sort_by, limit=limit,
        now=_now(),
    )), detail)


@mcp.tool(
    description=(
        "Compare every way from one city to another on one date in ONE table: flight "
        "(cheapest and fastest), train (cheapest class and fastest), bus (cheapest) and "
        "intercity cab, with departure, arrival, travel time, door-to-door time (airports and "
        "stations included), total for all travellers and per person. Ends with Cheapest, "
        "Fastest door-to-door and Best balance, each with its reason. Every option has a "
        "quote_id; nothing is booked. To rank quotes of one kind, use compare_options."
    ),
    annotations=READ_ONLY,
)
@safe_tool
def compare_modes_route(
    origin: CityArg,
    destination: CityArg,
    date: DateArg,
    passengers: PassengersArg = 1,
) -> dict[str, Any]:
    from receipts.domain import modes

    ratelimit.check()
    return _timed(lambda s: modes.compare_route(
        s, origin=origin, destination=destination, date=date, passengers=passengers,
        now=_now()))


@mcp.tool(
    description=(
        "Overview of a destination, from memory and instantly: country, airports, local time, "
        "stay types, real landmarks and things to do, and places worth adding (worth_adding: "
        "ranked by rough travel time, labelled day trip / 1-2 nights / 2+ nights, filtered to "
        "the trip length if nights is given), and optionally how to get there from from_city. "
        "Use it for 'tell me about X', 'what's nearby' or when a city name is unclear. Books "
        "nothing."
    ),
    annotations=READ_ONLY,
)
@safe_tool
def destination_info(
    city: CityArg,
    from_city: Annotated[str | None, Field(description="Optional city the user travels from.")] = None,
    nights: Annotated[int | None, Field(description="Optional trip length in nights, 1 to 30.")] = None,
) -> dict[str, Any]:
    from receipts.domain import destination

    return destination.info(city, _now(), from_city, nights)


@mcp.tool(
    description=(
        "Plan a whole trip in ONE call instead of four to six: the 3 cheapest outbound (and "
        "return) flights, 5 stays, 3 top activities, airport transfers timed to the flights "
        "(shuttle or private car, both ways), and up to 3 packages (cheapest, best value, "
        "comfort) with totals against the budget. Every option has a quote_id; nothing is "
        "booked. Book a package with book_trip(trip_id, quote_ids): one preview, one yes."
    ),
    annotations=READ_ONLY,
)
@safe_tool
def plan_trip(
    origin: CityArg,
    destination: CityArg,
    depart: Annotated[str, Field(description="Departure date, YYYY-MM-DD.")],
    return_date: Annotated[str | None, Field(description="Optional return date, YYYY-MM-DD.")] = None,
    travellers: Annotated[int, Field(description="Number of travellers, 1 to 8.")] = 1,
    nights: Annotated[int | None, Field(description="Nights to stay when there is no return date. Default 3.")] = None,
    budget_rupees: Annotated[float | None, Field(description="Optional total budget in rupees.")] = None,
    style: Annotated[str, Field(description="'balanced' (default), 'budget' or 'comfort'.")] = "balanced",
    include_transfers: Annotated[bool, Field(description=(
        "Add airport transfers timed to the flights (default true).")) ] = True,
    detail: DetailArg = "brief",
    include_ground: Annotated[bool, Field(description=(
        "Also add 'Getting there': flight vs train vs bus vs cab for the outbound date, as "
        "compare_modes_route (default false).")) ] = False,
) -> dict[str, Any]:
    from receipts.domain import plan

    ratelimit.check()
    return brief.shape("plan_trip", _timed(lambda s: plan.plan(
        s, origin=origin, destination=destination, depart=depart, return_date=return_date,
        travellers=travellers, nights=nights, budget_rupees=budget_rupees, style=style,
        now=_now(), include_transfers=bool(include_transfers),
        include_ground=bool(include_ground),
    )), detail)


TripArg = Annotated[str, Field(description="The trip_id from create_trip, e.g. 'trp_Ab3...'.")]
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True,
                        openWorldHint=False)


def _in_session(fn: Callable[[Any], dict[str, Any]]) -> dict[str, Any]:
    from receipts.db import session_scope

    with session_scope() as session:
        return fn(session)


@mcp.tool(
    description=(
        "Start a trip with a total budget in rupees, once, before booking. Returns the trip_id, "
        "the only key to this trip: pass it to every later call. Show the user the FULL "
        "trip_id once and tell them to keep it private; it resumes the trip in any chat "
        "(receipts show it shortened). Next: search, then book_item(trip_id, quote_id). Bad "
        "input: ok: false with the reason."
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
    detail: DetailArg = "brief",
) -> dict[str, Any]:
    return brief.shape("create_trip", _create_trip(
        budget_rupees, travellers, home_city, label, preferences), detail)


def _create_trip(budget_rupees: float, travellers: int, home_city: str | None,
                 label: str | None, preferences: str | None) -> dict[str, Any]:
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
        "Book a search result in two steps. Step 1 (trip_id, quote_id): It books nothing; it "
        "returns status awaiting_confirmation, the details, the cancellation terms "
        "(free_cancellation_until, refund_if_cancelled_now, the 60-minute regret window) and a "
        "confirmation_id valid 15 minutes. Show the summary, point out anything that differs "
        "from what they asked (traveller_warning, budget_warning), and say any warning before "
        "asking for the yes. Step 2: only after a clear yes, call again with the "
        "confirmation_id. Never call step 2 without the user's yes. Several confirmations can "
        "be open at once. Safe to retry: a repeat returns the original booking with "
        "duplicate: true and charges nothing. The booking reply gives the booking_id, the "
        "receipt_id and its receipt number, a receipt link and the budget left; offer "
        "verify_receipt only if asked. Over budget still books, with budget_warning. To change "
        "or cancel, use preview_change."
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
    detail: DetailArg = "brief",
) -> dict[str, Any]:
    return brief.shape("book_item", _book_item(trip_id, quote_id, confirmation_id), detail)


def _book_item(trip_id: str, quote_id: str, confirmation_id: str | None) -> dict[str, Any]:
    from receipts.domain import booking

    ratelimit.check(trip_id=trip_id, write=True)
    if not confirmation_id:  # step 1 (D40): details, terms and a confirmation_id only
        first = _in_session(lambda s: booking.request_confirmation(
            s, trip_id=trip_id, quote_id=quote_id, now=_now()))
        if "duplicate_receipt_id" not in first:
            return first
        return _in_session(lambda s: _with_email(
            s, booking.reply(s, first["duplicate_receipt_id"], True),
            first["duplicate_receipt_id"], None))

    def book(s: Any) -> tuple[str, bool, dict[str, Any] | None]:
        rid, dup = booking.book(s, trip_id=trip_id, quote_id=quote_id,
                                confirmation_id=confirmation_id, now=_now())
        # D51: queued in the booking's own transaction: commit means queued, rollback none.
        return rid, dup, None if dup else mailer.enqueue(
            s, trip_id=trip_id.strip(), receipt_id=rid, template="book", now=_now())

    receipt_id, duplicate, email = _in_session(book)
    mailer.wake.set()
    try:
        return _in_session(lambda s: _with_email(
            s, booking.reply(s, receipt_id, duplicate), receipt_id, email))
    except Exception:
        logging.getLogger("receipts").exception("read-back failed for %s", receipt_id)
        return {
            "ok": False,
            "error": (f"The booking was saved with receipt {receipt_id}, but reading it back "
                      "failed. Do not book it again."),
            "alternatives": [f"Call verify_receipt with receipt_id {receipt_id}",
                             "Call get_trip_summary to see the booking"],
        }


def _with_email(s: Any, out: dict[str, Any], receipt_id: str,
                email: dict[str, Any] | None) -> dict[str, Any]:
    """Add the honest email state of this receipt to a write reply (D51)."""
    if isinstance(out, dict) and out.get("ok") is True:
        e = email or mailer.status_for(s, receipt_id)
        if e is None:
            e = mailer.enqueue_status_without_row()
        # D2: changed, trip_total and remaining_budget stay the last keys.
        tail = {k: out.pop(k) for k in ("changed", "trip_total", "remaining_budget") if k in out}
        out["email"] = e
        out.update(tail)
    return out


def _approve_tool(trip_id: str, preview_id: str | None, action: str) -> dict[str, Any]:
    from receipts.domain import changes

    ratelimit.check(trip_id=trip_id, write=True)

    def approve(s: Any) -> tuple[str, bool, dict[str, Any] | None]:
        rid, dup = changes.approve(s, trip_id=trip_id, preview_id=preview_id, action=action,
                                   now=_now())
        return rid, dup, None if dup else mailer.enqueue(
            s, trip_id=trip_id.strip(), receipt_id=rid, template=action, now=_now())

    receipt_id, duplicate, email = _in_session(approve)
    mailer.wake.set()
    try:
        return _in_session(lambda s: _with_email(
            s, changes.reply(s, receipt_id, duplicate), receipt_id, email))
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
        "Dry run of a change or cancellation (also used for repairs from find_repairs); it "
        "changes nothing. Arguments: trip_id, booking_id, action 'change' or 'cancel', and for "
        "a change new_quote_id from a fresh search of the same kind. Returns a preview_id, the "
        "refund (sample-data policy: full 48+ hours before start, 50% within 48 hours, none "
        "after; full for a provider disruption or a delay of 3+ hours), any new charge, the net "
        "and the budget after. Get a clear yes, then call change_booking or cancel_booking "
        "with the preview_id within 15 minutes. Bad input: ok: false with the reason."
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
    detail: DetailArg = "brief",
) -> dict[str, Any]:
    from receipts.domain import changes

    ratelimit.check(trip_id=trip_id)
    return brief.shape("preview_change", _in_session(lambda s: changes.preview(
        s, trip_id=trip_id, booking_id=booking_id, action=action, new_quote_id=new_quote_id,
        now=_now())), detail)


@mcp.tool(
    description=(
        "Apply a previewed change after the user has seen the preview and said yes. Arguments: "
        "trip_id and preview_id (from preview_change with action 'change'). Refunds the old "
        "booking, charges the new one, moves the seats or rooms, and returns the receipt. Safe "
        "to retry: a repeat returns the original receipt with duplicate: true. A preview made "
        "before another change to the trip is rejected. Without a preview_id it refuses. "
        "Fails with ok: false and the reason."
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
    detail: DetailArg = "brief",
) -> dict[str, Any]:
    return brief.shape("change_booking", _approve_tool(trip_id, preview_id, "change"), detail)


@mcp.tool(
    description=(
        "Cancel a booking after the user has seen the preview and said yes. Arguments: trip_id "
        "and preview_id (from preview_change with action 'cancel'). Refunds exactly the "
        "previewed amount, frees the seats or rooms and returns the receipt. Items that "
        "depended on it stay booked; dependents_warning lists them. Safe to retry: a repeat "
        "returns the original receipt with duplicate: true. Without a preview_id it refuses. "
        "Fails with ok: false and the reason."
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
    detail: DetailArg = "brief",
) -> dict[str, Any]:
    return brief.shape("cancel_booking", _approve_tool(trip_id, preview_id, "cancel"), detail)


IdListArg = Annotated[list[str] | None, Field(description=(
    "Leave out on the first call. After the user's yes, pass the list from the first call "
    "exactly as given."))]


def _email_text(emails: list[dict[str, Any]]) -> str | None:
    """One line for several receipts' email states, e.g. '3 queued to r***@gmail.com'."""
    if not emails:
        return None
    first = emails[0]
    if first["status"] in ("disabled", "not_set"):
        return first["status_text"]
    counts: dict[str, int] = {}
    for e in emails:
        counts[e["status"]] = counts.get(e["status"], 0) + 1
    to = next((e.get("to") for e in emails if e.get("to")), None)
    return (", ".join(f"{n} {st}" for st, n in counts.items())
            + (f" to {to}" if to else "") + " (one email per receipt)")


def _bundle_reply(s: Any, results: list[tuple[str, bool]], emails: list[dict[str, Any]],
                  action: str) -> dict[str, Any]:
    from receipts.domain import booking, changes

    items, any_new = [], False
    last: dict[str, Any] = {}
    for rid, dup in results:
        one = (booking.reply(s, rid, dup) if action == "book" else changes.reply(s, rid, dup))
        if one.get("ok") is not True:
            return one
        b = one["booking"]
        entry = {"booking_id": b["booking_id"], "kind": b["kind"], "what": b["what"],
                 "starts": b["starts"], "price": b["price"],
                 "receipt_id": one["receipt"]["receipt_id"], "seq": one["receipt"]["seq"],
                 "page": one["page"], "duplicate": dup}
        if action == "cancel":
            entry["refund"] = one["refund"]
        else:
            c = one.get("cancellation") or {}
            if c.get("free_cancellation_until"):
                entry["free_cancellation_until"] = c["free_cancellation_until"]
        items.append(entry)
        any_new = any_new or not dup
        last = one
    n = len(items)
    if action == "book":
        msg = (f"Booked all {n} item(s) in one go." if any_new else
               "These were already booked, so here are the original receipts. Nothing new was "
               "charged.")
    else:
        from receipts.domain.formatting import inr
        from receipts.models import Receipt

        refund_paise = sum(int(s.get(Receipt, rid).payload.get("refund_paise") or 0)
                           for rid, _ in results)
        msg = (f"Cancelled all {n} booking(s). Total refund {inr(refund_paise)}." if any_new
               else "These were already cancelled, so here are the original receipts. Nothing "
                    "was cancelled again.")
    out: dict[str, Any] = {
        "ok": True, "status": "confirmed" if action == "book" else "cancelled",
        "duplicate": not any_new, "message": msg, "items": items,
    }
    if action == "cancel":
        out["total_refund"] = inr(refund_paise)
    out["emails"] = emails
    et = _email_text(emails)
    if et:
        out["email_text"] = et
    if last.get("budget_warning"):
        out["budget_warning"] = last["budget_warning"]
    out["next_step"] = ("Show the summary: each item with its receipt, the trip total and the "
                        "budget left. Every receipt can be checked with verify_receipt.")
    out["changed"] = msg
    out["trip_total"] = last.get("trip_total")
    out["remaining_budget"] = last.get("remaining_budget")
    return out


def _bundle_write(trip_id: str, ids: list[str], extra: list[str] | None,
                  action: str) -> dict[str, Any]:
    from receipts.domain import bundle

    def run(s: Any) -> tuple[list[tuple[str, bool]], list[dict[str, Any]]]:
        if action == "book":
            res = bundle.book_all(s, trip_id=trip_id, quote_ids=ids, confirmation_ids=extra,
                                  now=_now())
        else:
            res = bundle.cancel_all(s, trip_id=trip_id, preview_ids=ids, now=_now())
        # D51: one email per new receipt, queued in the SAME transaction as the bundle.
        mails = []
        for rid, dup in res:
            e = None if dup else mailer.enqueue(s, trip_id=trip_id.strip(), receipt_id=rid,
                                                template=action, now=_now())
            mails.append(e or mailer.status_for(s, rid) or mailer.enqueue_status_without_row())
        return res, mails

    results, emails = _in_session(run)
    mailer.wake.set()
    try:
        return _in_session(lambda s: _bundle_reply(s, results, emails, action))
    except Exception:
        logging.getLogger("receipts").exception("bundle read-back failed")
        rids = ", ".join(r for r, _ in results)
        return {"ok": False,
                "error": (f"The {'bookings were' if action == 'book' else 'cancellations were'} "
                          f"saved (receipts {rids}), but reading them back failed. Do not "
                          "repeat it."),
                "alternatives": ["Call get_trip_summary to see the trip",
                                 "Call verify_receipt with each receipt_id"]}


@mcp.tool(
    description=(
        "Book several search results together (a package from plan_trip, or a flight, stay and "
        "transfers) with ONE preview and ONE yes. Step 1 (trip_id, quote_ids): books nothing; "
        "returns every item, the total, the budget after, each free-cancellation deadline and "
        "the confirmation_ids. Expired quotes are refreshed; say so if a price changed. Step 2, "
        "only after a clear yes: call again with quote_ids and confirmation_ids exactly as "
        "returned. All or nothing: if any item fails, nothing is booked. Each item gets its own "
        "receipt. Safe to retry: booked items come back as duplicates, charged once. Up to 8 "
        "items."
    ),
    annotations=WRITE,
)
@safe_tool
def book_trip(
    trip_id: TripArg,
    quote_ids: Annotated[list[str], Field(description="The quote_ids to book together, 1 to 8.")],
    confirmation_ids: IdListArg = None,
    detail: DetailArg = "brief",
) -> dict[str, Any]:
    from receipts.domain import bundle

    ratelimit.check(trip_id=trip_id, write=True)
    if not confirmation_ids:
        return brief.shape("book_trip", _in_session(lambda s: bundle.preview_booking(
            s, trip_id=trip_id, quote_ids=quote_ids, now=_now())), detail)
    return brief.shape("book_trip", _bundle_write(trip_id, quote_ids, confirmation_ids, "book"),
                       detail)


@mcp.tool(
    description=(
        "Cancel every active booking on the trip with ONE preview and ONE yes. Step 1 "
        "(trip_id): cancels nothing; returns each booking's exact refund (as if cancelled now, "
        "in this order), the total refund, the budget after and the preview_ids. Step 2, only "
        "after a clear yes: call again with preview_ids exactly as returned. All or nothing: if "
        "any refund differs from the preview by then, nothing is cancelled. Each cancellation "
        "gets its own receipt. Safe to retry. To cancel one booking, use preview_change."
    ),
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True,
                                openWorldHint=False),
)
@safe_tool
def cancel_trip(
    trip_id: TripArg,
    preview_ids: IdListArg = None,
    detail: DetailArg = "brief",
) -> dict[str, Any]:
    from receipts.domain import bundle

    ratelimit.check(trip_id=trip_id, write=True)
    if not preview_ids:
        return brief.shape("cancel_trip", _in_session(lambda s: bundle.preview_cancel(
            s, trip_id=trip_id, now=_now())), detail)
    return brief.shape("cancel_trip", _bundle_write(trip_id, preview_ids, None, "cancel"),
                       detail)


@mcp.tool(
    description=(
        "Day-by-day plan of the trip in local times: flights (with landing time), check-in and "
        "check-out, nights covered, activities and transfers, and any night without a stay. "
        "Argument: trip_id. Use it for 'show my itinerary'. Reads only."
    ),
    annotations=READ_ONLY,
)
@safe_tool
def get_itinerary(trip_id: TripArg) -> dict[str, Any]:
    from receipts.domain import itinerary_view

    ratelimit.check(trip_id=trip_id)
    return _timed(lambda s: itinerary_view.itinerary(s, trip_id))


@mcp.tool(
    description=(
        "Send a fresh copy of a booking, change or cancellation email, e.g. when the user did "
        "not get it or added their email after booking. Arguments: trip_id and the receipt_id "
        "of the booked item (from get_trip_summary). Goes only to the trip's consented address "
        "(set_contact_email first). At most 2 copies per receipt, 2 minutes apart; no copy "
        "while one is still on its way. The reply's email status is honest: queued is not sent."
    ),
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False,
                                openWorldHint=False),
)
@safe_tool
def resend_confirmation(
    trip_id: TripArg,
    receipt_id: Annotated[str, Field(description="The receipt_id of the booking, e.g. 'rc_Ab1...'.")],
) -> dict[str, Any]:
    ratelimit.check(trip_id=trip_id, write=True, contact=True)
    out = _in_session(lambda s: mailer.resend(s, trip_id=trip_id, receipt_id=receipt_id,
                                              now=_now()))
    mailer.wake.set()
    return out


@mcp.tool(
    description=(
        "Reset exactly one trip, given by trip_id, to empty so a test can start fresh: removes "
        "its bookings, receipts and ledger entries, frees their seats and rooms, and keeps the "
        "budget. Reset is a demo-only tool: the old receipts can no longer be verified, and the "
        "reset is recorded as receipt #1 of the new chain. It never touches another trip. There "
        "is no way to reset all trips from here. If the user asks to reset everything, reset "
        "only the current trip and tell them that only this trip was reset. Anything but one "
        "valid trip_id (such as 'all') is refused. Use it only when the user asks to start over."
    ),
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True,
                                openWorldHint=False),
)
@safe_tool
def reset_demo_data(trip_id: TripArg, detail: DetailArg = "brief") -> dict[str, Any]:
    from receipts.domain import reset

    ratelimit.check(trip_id=trip_id if isinstance(trip_id, str) else None, write=True)
    receipt_id, counts = _in_session(lambda s: reset.reset(s, trip_id, _now()))
    return brief.shape("reset_demo_data",
                       _in_session(lambda s: reset.reply(s, receipt_id, counts)), detail)


@mcp.tool(
    description=(
        "DEMO TOOL: simulates a provider disruption on one booking of this trip only. Real "
        "inventory and other trips are not affected. Use it only when the user asks to test or "
        "break their trip. It is demo-only: any refunds that follow are sample-data refunds for "
        "the demo. Arguments: trip_id, booking_id and kind: 'flight_cancelled', "
        "'flight_delayed' (with delay_hours 1 to 24), 'stay_unavailable' or 'activity_closed'. "
        "No money moves; it returns the items now at risk and a receipt. Then call "
        "find_repairs. Repeating it returns the original receipt with duplicate: true."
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
    detail: DetailArg = "brief",
) -> dict[str, Any]:
    return brief.shape("break_my_trip", _break_my_trip(trip_id, booking_id, kind, delay_hours),
                       detail)


def _break_my_trip(trip_id: str, booking_id: str, kind: str,
                   delay_hours: int | None) -> dict[str, Any]:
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
        "List what a disruption broke and how to fix it, in repair order (the disrupted item, "
        "then stays, then activities). Argument: trip_id. Each step has why it is at risk, the "
        "refund, up to 3 real options quoted for 15 minutes (net_cost, fits_budget), a cancel "
        "option and the preview_change call. Repair in the order given: preview_change, a clear "
        "yes, then change_booking or cancel_booking. Call find_repairs again after each repair. "
        "If repairable is false, say why and what could change. Never suggest an option that "
        "isn't listed. It writes only quotes."
    ),
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False,
                                openWorldHint=False),
)
@safe_tool
def find_repairs(trip_id: TripArg, detail: DetailArg = "brief") -> dict[str, Any]:
    from receipts.domain import disruptions

    ratelimit.check(trip_id=trip_id)
    return brief.shape("find_repairs",
                       _timed(lambda s: disruptions.find_repairs(s, trip_id, _now())), detail)


@mcp.tool(
    description=(
        "Show a trip: each booked item (status, dates, price, booking_id, cancellation terms as "
        "they stand now), the budget, trip total and remaining budget from the ledger, whether "
        "the receipt chain is intact, and open disruptions (then call find_repairs). Argument: "
        "trip_id. Use it when the user asks what is booked or how much is left."
    ),
    annotations=READ_ONLY,
)
@safe_tool
def get_trip_summary(trip_id: TripArg, detail: DetailArg = "brief") -> dict[str, Any]:
    from receipts.domain import trips

    ratelimit.check(trip_id=trip_id)

    def run(s: Any) -> dict[str, Any]:
        from receipts.domain import fx
        from receipts.domain.ledger import totals

        out = trips.summary(s, trip_id, _now())
        if out.get("ok") is True:
            out["emails"] = mailer.trip_emails(s, out["trip_id"])
            out["trip_total_indicative"] = fx.text(totals(s, out["trip_id"]).net_paise)
            out["fx_note"] = fx.NOTE
        return out

    return brief.shape("get_trip_summary", _in_session(run), detail)


@mcp.tool(
    description=(
        "Save the email address for this trip's booking confirmations, or remove it with "
        "consent=false. Ask the user first and pass consent=true only after they agree. The "
        "address is never put in a receipt and replies show it masked. Emails are sent after "
        "each booking, change or cancellation, are marked as sample data, and the reply's "
        "email field says honestly whether one was queued, sent, logged or not sent."
    ),
    annotations=WRITE,
)
@safe_tool
def set_contact_email(
    trip_id: TripArg,
    email: Annotated[str | None, Field(description="The user's email address. Leave out with consent=false.")] = None,
    consent: Annotated[bool, Field(description="True only after the user agreed to confirmation emails; false removes the address.")] = True,
) -> dict[str, Any]:
    ratelimit.check(trip_id=trip_id, write=True, contact=True)
    return _in_session(lambda s: mailer.set_contact(
        s, trip_id=trip_id, email=email, consent=consent, now=_now()))


@mcp.tool(
    description=(
        "Show a trip's full audit trail: every receipt in order (seq, receipt_id, action, hash, "
        "prev_hash) and every ledger entry (charge or refund, amount, booking_id), with a check "
        "that charges minus refunds equals the trip total. Argument: trip_id. Use it when the "
        "user wants to audit the money. Also the resource trip://{trip_id}/ledger."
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
        "Rank 2 to 5 quotes of one kind and say which to take. Use it after a search when the "
        "user asks which option to pick, and always give them the reason: explanation is one "
        "short paragraph. priority: 'balanced' (default), 'cheapest', 'earliest' or "
        "'best_rated'. Flags a flight landing 00:00-06:00 (late check-in) and options over "
        "budget; runner_up_wins_if says what would change the pick. It only reads. Expired "
        "quotes: search again. Fails with ok: false and the reason."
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
        "Split a trip's net spend (charges minus refunds, from the ledger) between 2 to 9 "
        "people, given as a number or a list of short names, with optional weights such as "
        "[2, 1, 1]. Use it when the user asks who owes what. The shares add up exactly. It "
        "only reads: nothing is charged and names are not stored. Fails with ok: false and the "
        "reason."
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
        "Show one receipt in full, when the user asks for their receipt or an audit. "
        "Argument: receipt_id (from any write, or get_ledger). Returns receipt_text, rebuilt "
        "from the database on every call (what happened, amounts, trip total, hash and previous "
        "hash; it starts with a warning if the receipt no longer checks out), and page, a "
        "read-only link to the same text. Show receipt_text to the user as it is. For a "
        "detailed proof, call verify_receipt. An unknown receipt_id returns ok: false."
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
        "Prove a receipt is genuine. Argument: receipt_id. Re-reads the database and checks "
        "that (1) the receipt still matches its hash, (2) its trip's chain of receipts links "
        "correctly up to it, and (3) the ledger entries and booking it records still match. "
        "Returns valid: true or false, a plain summary and each check. An unknown receipt_id "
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
    worker = None
    if os.environ.get("DATABASE_URL"):
        await anyio.to_thread.run_sync(warm_up)
        if mailer.mode() != "off":  # D51: deliver queued confirmations after commit
            from receipts.db import get_engine

            worker = mailer.Worker(get_engine())
            worker.start()
    try:
        async with _sdk_lifespan(a) as state:
            yield state
    finally:
        if worker is not None:
            worker.stop()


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
