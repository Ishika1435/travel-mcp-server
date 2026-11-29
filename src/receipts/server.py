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
from mcp_types import ToolAnnotations
from pydantic import Field
from starlette.requests import Request
from starlette.responses import JSONResponse

from receipts import __version__
from receipts.config import IST, WINDOW_START
from receipts.domain import search
from receipts.domain.cities import city_list
from receipts.domain.formatting import window_text
from receipts.errors import safe_tool

logging.basicConfig(level=logging.INFO)

INSTRUCTIONS = f"""\
Receipts, Not Promises: plan, book, change and cancel a trip within India.
All inventory is sample data (synthetic flights, stays and activities) for 10 cities:
{city_list()}. Travel dates {window_text()}. Prices are in Indian rupees, times in IST.
Every search result has a quote_id that holds its price for 15 minutes.
Every result has ok: true or ok: false. When ok is false, tell the user the error in plain
words and offer the alternatives it lists. No login is needed."""

READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=False)

mcp = MCPServer(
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
        "reason."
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
        "ok: false with a plain reason."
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
        "Invalid input returns ok: false with a plain reason."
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
    return _timed(lambda s: search.search_activities(
        s, city=city, date=date, participants=participants, category=category,
        max_price_rupees=max_price_rupees, sort_by=sort_by, limit=limit, now=_now(),
    ))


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
