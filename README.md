# Receipts, Not Promises

A travel app with no screens. It is delivered only as an MCP server (SEED Hackathon 2026,
"No Screens"). Any AI assistant can use it to plan, book, change, cancel, break and repair a
trip anywhere in the world. Every write returns a **receipt**: re-read from the database after commit,
hash-chained to the trip's earlier receipts, and checkable with `verify_receipt`.

- **Live endpoint:** `https://receipts-mcp.onrender.com/mcp` (Streamable HTTP; no login, no
  API key)
- **Health check:** `https://receipts-mcp.onrender.com/health`
- **Receipt pages:** `https://receipts-mcp.onrender.com/receipt/<receipt_id>` (plain text,
  read-only)
- **Version:** 0.9.0 on branch `mentor-feedback` (26 tools). The live endpoint runs 0.7.1
  (18 tools) until 0.9.0 is deployed.

**Real places, simulated travel.** About 520 real cities in 100+ countries (OurAirports
reference data), with real time zones, airports, distances, neighbourhoods and, for about 50
major destinations, real landmarks, museums, markets and experiences. Every flight, room,
tour, transfer, price and availability is **sample data**: synthetic, generated on demand for
today to one year ahead (the original 10 Indian cities keep their fixed Dec 2026 to Mar 2027
seed). No real booking or payment is ever made. Money is charged, refunded and recorded in
Indian rupees; US$/€/£ figures are indicative only, at fixed sample rates. Times are local to
each city.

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
| Explore | `destination_info(city, from_city?, nights?)`: country, local time, airports, stay types, real landmarks and places worth adding, ranked by rough travel time and labelled day trip / 1-2 nights / 2+ nights. |
| Plan in one call | `plan_trip(origin, destination, depart, return_date?, travellers, budget_rupees?, include_transfers?)`: outbound and return flights, stays, activities, airport transfers timed to the flights (both ways), and cheapest / best-value / comfort packages with totals, indicative US$/€/£ and `quote_ids` ready for `book_trip`. |
| Plan | `create_trip` (budget, travellers) then `search_flights`, `search_stays` (hotels, resorts, villas, apartments, hostels, homestays), `search_activities`, `search_transfers` (shared shuttle per traveller or private car per car, to the city or to the airport). Each result has a `quote_id` that holds its price for 15 minutes, and its cancellation terms (`free_cancellation_until`, `refund_if_cancelled_now`). |
| Ground transport | `search_trains(origin, destination, date, passengers, travel_class?, max_price_rupees?, sort_by, limit)` (India: SL, 3AC, 2AC, 1AC per person with berths left per class; elsewhere STD or FIRST), `search_buses(...)` (AC sleeper, AC seater, non-AC; mostly evening departures) and `search_cabs(origin, destination \| city, date, passengers, kind=intercity\|local_ride\|local_rental, hours?)` (per car: sedan up to 4, SUV up to 6). Same country only, up to about 2,500 km by train and 1,500 km by bus or cab. Each result has a `quote_id` held 15 minutes and the same cancellation terms as a flight; they book, change, cancel and show in receipts and the itinerary like flights (D58). |
| Compare ways to get there | `compare_modes_route(origin, destination, date, passengers)`: one table of flight (cheapest and fastest), train (cheapest class and fastest), bus and intercity cab, with travel time, door-to-door time (+2.5 h for airports, +1 h trains, +45 min buses), total and per person, then Cheapest / Fastest door-to-door / Best balance, each with its reason. `plan_trip(..., include_ground=true)` adds the same table as "Getting there"; `destination_info(city, from_city)` lists the ground modes with their fares and times. Read-only (quotes only). |
| Choose | `compare_options(trip_id, quote_ids, priority)` ranks 2 to 5 quotes of one kind with a documented score and says why, including what would make the runner-up win; a flight landing 00:00 to 06:00 is not the best pick when an option within budget costs at most 30% more (D46, D47). Read-only. |
| Book | Two steps (D40). `book_item(trip_id, quote_id)` books nothing: it returns the details, the cancellation terms and a `confirmation_id`. After the user says yes, `book_item(trip_id, quote_id, confirmation_id)` books. Safe to retry. |
| Book a whole trip | `book_trip(trip_id, quote_ids)` books nothing and returns ONE combined preview (every item, total, budget after, each free-cancellation deadline) and the `confirmation_ids`. After one yes, `book_trip(trip_id, quote_ids, confirmation_ids)` books everything in one transaction: all or nothing, one receipt per item, safe to retry (D55). |
| Day by day | `get_itinerary(trip_id)`: the trip by local day, with landing times, check-in/out, nights covered, activities and transfers, and any night without a stay. Read-only. |
| Cancel a whole trip | `cancel_trip(trip_id)` cancels nothing and returns each booking's exact refund and the total. After one yes, `cancel_trip(trip_id, preview_ids)` cancels all in one transaction; if any refund has changed since the preview, nothing is cancelled (D55). |
| Emails | `set_contact_email(trip_id, email, consent)` (masked in replies, never in a receipt) and `resend_confirmation(trip_id, receipt_id)` (D51, D57). |
| Change or cancel | `preview_change` (a dry run showing the refund and net amount) then `change_booking` or `cancel_booking` with the `preview_id`, after a clear yes. |
| Break | `break_my_trip(trip_id, booking_id, kind)`: a **demo tool** that simulates a provider disruption on one booking of this trip only. |
| Repair | `find_repairs(trip_id)` lists what is broken or at risk, in repair order, with real options and their cost, and a `recommended_plan`: one option per step, the trip total after and whether the whole repair fits the budget. Each repair is applied through `preview_change` and then `change_booking` or `cancel_booking`. |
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

## Confirmation emails (D51, D57)

- An email is stored only with the user's consent (`set_contact_email`), in its own table:
  never in a receipt, the trip's preferences or a log line. Replies show it masked.
- A non-duplicate book, change or cancel queues one email **in the same transaction**:
  commit means queued, rollback means no email. A worker sends it after commit; a failed email
  never affects a booking. Replies say honestly `queued`, `sent` (only after Brevo answered
  2xx), `logged` (test mode), `failed`, `skipped` (a limit) or `not_set`.
- `resend_confirmation` queues a copy to the current consented address: at most 2 per
  receipt, 2 minutes apart, never while one is still queued or sending, inside every cap.
- Caps: 3 addresses per trip, 10 emails per trip, 5 per recipient per day, `EMAIL_DAILY_CAP`
  per server per day (default 200; Brevo's free plan allows 300).
- Content comes from the receipt only (no user-written text) and starts with
  "SIMULATED BOOKING - sample data".

### Brevo setup

1. In Brevo: **Senders, Domains & Dedicated IPs → Senders**: add and verify the sender
   address. **SMTP & API → API keys**: create a key (starts `xkeysib-`). If **Security →
   Authorised IPs** is on, either add your IP (local) or turn it off (Render's outgoing IPs
   change), or every send fails with HTTP 401.
2. Set these environment variables (never commit them; nothing in the repo reads a file):

   | Variable | Value |
   |---|---|
   | `EMAIL_MODE` | `brevo` to send; `log` to log instead of sending (test mode); `off` (default) |
   | `BREVO_API_KEY` | the key |
   | `EMAIL_FROM` | the verified sender address |
   | `EMAIL_FROM_NAME` | optional, default "Receipts, Not Promises" |
   | `EMAIL_DAILY_CAP` | optional, default 200 |

   - **Local (PowerShell):** `$env:EMAIL_MODE="brevo"; $env:BREVO_API_KEY="..."; $env:EMAIL_FROM="..."`
     in the same terminal that starts uvicorn. The worker starts only if `EMAIL_MODE` is not
     `off` when the server starts.
   - **Render:** the web service → **Environment** → add the same variables (mark the key as
     secret) → save; Render redeploys. Do this only when you deploy.
3. Check: book something with an address set, then `get_trip_summary`: the email shows
   `sent` once Brevo accepted it, or `failed` with a short reason (`HTTP 401 unauthorized`:
   key or authorised IPs; `HTTP 400`: usually an unverified sender). The key is never logged
   or returned.
4. A free-mail sender (e.g. `@gmail.com`) is accepted by Brevo once verified, but receiving
   providers may file it as spam because Brevo's servers are not Gmail's (DMARC). Check the
   spam folder; a sender on your own domain with Brevo's DNS records fixes it.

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
  472 tests (471 pass; 1 skips itself when the seed has no matching activity), including:
  - receipt chains and tamper checks
  - capacity races (8 trips for the last seat)
  - stale and duplicate approvals
  - two repairs of the same disruption racing (one applies, the other comes back stale)
  - `break_my_trip` racing an open preview
  - one `confirmation_id` sent five times at once (one booking)
  - the regret window: 59 and 61 minutes, items that have started, once per item, 3 per trip
  - whole-trip booking all-or-nothing and retries, cancellation refunds exact even when the
    regret-window limit changes them, a changed refund aborting everything
  - a regression test for each bug found in manual testing of 0.8.0 (D53)
- **Scenario tests** (44, covering S1 to S9 (S8: plan, book_trip, itinerary, break, repair, cancel_trip, verify; S9: trains, buses, cabs, compare_modes_route, booking a train and a cab), D40, the audit fixes, the live-test fixes, `compare_options` and `split_costs`) run on throwaway trips that reset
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
  - plan, bundle (book_trip, cancel_trip), itinerary_view, destination, attractions,
    generate, routes, mailer, fx
- `src/receipts/brief.py` turns replies into short summaries (D50); `detail='full'` gives
  every field.
- `src/receipts/migrations/` holds the Alembic migrations; `seed.py` holds the deterministic
  sample data.
- `docs/PLAN.md` is the plan. `docs/DECISIONS.md` records every decision with its reason
  (D0 to D57). `docs/PERFORMANCE.md` has every measurement.
