# Receipts, Not Promises

A travel app with no screens. It is delivered only as an MCP server (SEED Hackathon 2026,
"No Screens"). Any AI assistant can use it to plan, book, change, cancel, break and repair a
trip within India. Every write returns a **receipt**: re-read from the database after commit,
hash-chained to the trip's earlier receipts, and checkable with `verify_receipt`.

- **Live endpoint:** `https://receipts-mcp.onrender.com/mcp` (Streamable HTTP; no login, no
  API key)
- **Health check:** `https://receipts-mcp.onrender.com/health`
- **Receipt pages:** `https://receipts-mcp.onrender.com/receipt/<receipt_id>` (plain text,
  read-only)
- **Version:** 0.7.1 (18 tools)

All inventory is **sample data**: synthetic flights, stays and activities for 10 Indian cities,
1 Dec 2026 to 31 Mar 2027, with prices in rupees and times in IST. No real bookings or payments
are made.

## Connect

Add the endpoint URL as a custom connector (Claude) or MCP server (ChatGPT developer mode, MCP
Inspector). Nothing else is needed. Then ask, for example:

> Start a trip for 2 with a ₹60,000 budget. Find a flight from Delhi to Mumbai on 16 March
> and a hotel for two nights, and book the cheapest of each.
>
> Now break my trip: cancel the flight. What can we do?

## The demo story: plan, book, break, repair, audit

| Step | Tools |
|---|---|
| Plan | `create_trip` (budget, travellers) then `search_flights`, `search_stays`, `search_activities`. Each result has a `quote_id` that holds its price for 15 minutes, and its cancellation terms (`free_cancellation_until`, `refund_if_cancelled_now`). |
| Choose | `compare_options(trip_id, quote_ids, priority)` ranks 2 to 5 quotes of one kind with a documented score and says why, including what would make the runner-up win; a flight landing 00:00 to 06:00 is not the best pick when an option within budget costs at most 30% more (D46, D47). Read-only. |
| Book | Two steps (D40). `book_item(trip_id, quote_id)` books nothing: it returns the details, the cancellation terms and a `confirmation_id`. After the user says yes, `book_item(trip_id, quote_id, confirmation_id)` books. Safe to retry. |
| Change or cancel | `preview_change` (a dry run showing the refund and net amount) then `change_booking` or `cancel_booking` with the `preview_id`, after a clear yes. |
| Break | `break_my_trip(trip_id, booking_id, kind)`: a **demo tool** that simulates a provider disruption on one booking of this trip only. |
| Repair | `find_repairs(trip_id)` lists what is broken or at risk, in repair order, with real options and their cost. Each repair is applied through `preview_change` and then `change_booking` or `cancel_booking`. |
| Audit | `get_trip_summary`, `get_ledger` (also the resource `trip://{trip_id}/ledger`), `get_receipt`, `verify_receipt`. |
| Share | `split_costs(trip_id, people, shares)` splits the ledger's net spend between 2 to 9 people; the shares add up exactly (D46). Read-only; names are not stored. |
| Start over | `reset_demo_data(trip_id)` resets that one trip and nothing else. |

`ping` checks that the connection works.

## What makes the receipts trustworthy

- **Read-back.** Each write (book, change, cancel, disruption, reset) runs in one transaction
  under a trip row lock. The receipt is built from rows re-read from the database, and the
  reply is built in a fresh session after commit.
- **Hash chain per trip.** `hash = sha256(prev_hash + "\n" + canonical_json(payload))`,
  starting from `sha256("genesis:" + trip_id)`. A database trigger blocks updates to receipts.
  `verify_receipt` checks the receipt's hash, the chain from the start, and that the ledger
  entries and booking still match.
- **Ledger as the source of truth for money.** Charges and refunds are ledger entries. Trip
  total = charges minus refunds; remaining budget = budget minus trip total.
- **Readable receipts.** Every write reply includes `receipt_text` and a `page` link. The text
  is rebuilt from the database on every read and starts with a warning if the receipt no longer
  checks out.
- **Shareable receipts.** A receipt, its page and `verify_receipt` show the trip id shortened
  (`trp_xxxx…xxxx`), so sharing a receipt never gives access to the trip (D41).

## Break and repair (S5)

- **Kinds:** `flight_cancelled`, `flight_delayed` (1-24 hours), `stay_unavailable`,
  `activity_closed`. A disruption moves no money. It is recorded as a receipt listing the
  items now at risk (for example the hotel when the flight is cancelled).
- **A delay changes nothing that earlier receipts hash or verify against.** The new times are
  stored with the disruption and laid over the trip when reading.
- **`find_repairs`** works out what is at risk again on every call:
  - a stay is at risk if no flight on the trip reaches its city on the check-in day or the day
    before
  - an activity is at risk if its flight lands less than an hour before it starts, or nothing
    covers it any more

  It offers up to 3 real options per item, each with the refund, net cost, trip total after and
  whether it fits the budget, plus a cancel-only option. When nothing fits, it says
  `repairable: false`, gives the reasons and what the user could change, and lists the real
  over-budget options separately. It never invents an option, and it writes only quotes.
- **Who pays:**
  - 100% refund for the disrupted booking, and for a delay of 3 hours or more.
  - Knock-on items get 100% only while they are actually at risk.
  - Everything else follows the sample-data policy: 100% at 48 hours or more before start,
    50% within 48 hours, nothing after start.
  - The receipt states the refund basis.
- **A disruption closes only through an approved repair.** A short delay with nothing at risk
  stays open as "no action needed" and blocks nothing.

## Regret protection (D40)

- **Terms before booking.** Search results show `free_cancellation_until` and
  `refund_if_cancelled_now`. The `book_item` confirmation step, the booking reply,
  `get_trip_summary` and the book receipt show the full terms: basis, regret window and what
  happens after.
- **Every booking is confirmed.** The first `book_item` call returns
  `status: "awaiting_confirmation"` and a single-use `confirmation_id`. The confirmation is
  bound to the trip, the quote and the price and terms shown, and expires in 15 minutes. Only
  the second call, with that id, books. Several can be open at once, for example a flight and a
  hotel agreed together. A confirmation fails only if its quote expired, the price or terms
  changed, or the item sold out. The budget is checked again at booking.
- **The receipt records the confirmation.** The book receipt hashes the terms as booked, the
  terms shown, when they were shown and that the booking was confirmed. This proves the terms
  were returned before booking, not that the user said yes: only the assistant talks to the
  user.
- **The 60-minute regret window.** You get a full refund if you cancel or change within 60
  minutes of booking, before it starts, even inside 48 hours. It is used only when it beats
  the 48-hour policy. Limits: once per item per trip, at most 3 per trip, and none for
  bookings made by `change_booking`.
- **Known limit.** With no login (a SEED rule), the limits are per trip. A new trip gets new
  windows.

## Run it

Requires Python 3.13 and PostgreSQL 16.

```sh
pip install -e ".[dev]"
export DATABASE_URL=postgresql://user:pass@localhost:5432/receipts
python -m receipts.startup          # migrate and seed (deterministic, ~31,500 inventory rows)
uvicorn receipts.server:app --port 8000
python scripts/smoke.py http://localhost:8000/mcp
```

Or build the `Dockerfile`. `render.yaml` deploys the web service and a Postgres database on
Render. On startup the server migrates and seeds under an advisory lock.
`python -m receipts.reseed --yes` wipes every trip and reseeds; it is a CLI command only, not a
tool, and is tested on CI Postgres (`tests/unit/test_reseed.py`).

## Tests

- **Unit tests** run on a real Postgres in GitHub Actions on every push (`pytest tests/unit`):
  383 tests, including:
  - receipt chains and tamper checks
  - capacity races (8 trips for the last seat)
  - stale and duplicate approvals
  - two repairs of the same disruption racing (one applies, the other comes back stale)
  - `break_my_trip` racing an open preview
  - one `confirmation_id` sent five times at once (one booking)
  - the regret window: 59 and 61 minutes, items that have started, once per item, 3 per trip
- **Scenario tests** (38, covering S1 to S5, D40, the audit fixes, the live-test fixes, `compare_options` and `split_costs`) run on throwaway trips that reset
  themselves.
  - On every CI run, the job `scenarios-local` runs them against the commit's own server,
    started inside the runner, before anything is deployed.
  - Against the deployed URL:
    `gh workflow run ci.yml -f mcp_url=https://receipts-mcp.onrender.com/mcp`.

- **Honesty check:** `python scripts/honesty_check.py --url <mcp url> [--n 30]` runs
  break-and-repair scenarios on throwaway trips and checks every reported figure against the
  ledger and the trip summary, and every receipt with `verify_receipt`. The latest run is in
  [docs/HONESTY_REPORT.md](docs/HONESTY_REPORT.md).

The unit-test fixture drops the schema of the database in `DATABASE_URL`. Never point it at a
real database; it refuses Render URLs.

## Limits

- Sample data only. Inventory is shared by everyone, and trip ids are the only key, so keep
  yours private.
- Rate limits are per trip (300 calls and 60 writes a minute), with a high per-address ceiling
  for abuse only. A limit returns a plain "slow down" result, never an HTTP error.
- Hosted on Render's free tier: the service can sleep when idle, and the free database
  expires 30 days after creation (see D1).

## Repository

- `src/receipts/server.py` holds the MCP tools (thin) and the HTTP routes.
- `src/receipts/domain/` holds the logic:
  - search
  - quotes
  - booking
  - changes
  - disruptions
  - receipts
  - receipt_text
  - ledger
  - itinerary
  - reset
- `src/receipts/migrations/` holds the Alembic migrations; `seed.py` holds the deterministic
  sample data.
- `docs/PLAN.md` is the plan. `docs/DECISIONS.md` records every decision with its reason
  (D0 to D47).
