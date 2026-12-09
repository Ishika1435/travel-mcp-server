# Decisions

Each entry: the decision, why, and what it means for the build. Newest changes are dated.
Context: solo build. Prototype due **2 Dec 2026**, mentorship after, finale **9 Dec 2026**.

## D0 Priorities
**Decision.**
- Must have by 2 Dec: build steps 1–5 (deployed hello tool; seed + search; book + receipts +
  ledger with idempotency; itinerary + change/cancel + preview gate + budget; break_my_trip + repair).
- Should have: `recommend_plan` with simple scoring and a flip point; hash-chained receipts.
- After: `verify_claims` / honesty measurement, polish.
- If time runs short, cut `verify_claims` first, then `recommend_plan`.

**Why.** One person, about 4.5 days to the prototype. The demo story (plan, book, break,
repair, audit) needs steps 1–5 working end to end.

**Consequence.** The hash chain columns go into the schema at step 3. Adding them there is
cheap; adding them later means migrating existing receipts.

## D1 Hosting — revisit on 2 Dec
**Decision.** Render, Singapore region, **free tier for now** (free web service plus free
Postgres). A `/health` endpoint that doesn't touch the database is pinged every 10 minutes by
an external monitor, because the free service sleeps after 15 minutes idle. We build and test on
this until 2 Dec.

**Revisit on 2 Dec.** Move the web service to paid Starter ($7/mo) before submission, unless
SEED confirms that judges test live with us present.

**Free-tier limits**, checked against <https://render.com/docs/free> on 28 Nov 2026 (the page
shows no last-updated date):
- Web service
  - Spins down after 15 min with no inbound traffic.
  - Spin-up takes about a minute, which breaks the "a few seconds per tool" rule.
  - 750 free instance-hours per workspace per month. Running out suspends all free services
    until next month. One always-awake service uses about 720–744 h, so it just fits.
  - Render may restart a free service at any time.
  - The local filesystem is lost on restart.
- Postgres
  - Expires 30 days after creation. After that there's a 14-day grace period to upgrade,
    then the database is deleted.
  - 1 GB fixed storage.
  - No backups and no managed connection pooling.
  - Only one free database per workspace.
  - Created 28 Nov, so it expires about 28 Dec, after the 9 Dec finale.

**Consequences.**
- Keep no state on local disk.
- Keep the seed deterministic, and reseed with the CLI (there are no backups).
- Keep a small SQLAlchemy pool (pool_size 5).
- Accept that in-memory rate-limit counters reset when the service restarts.

### Deployment (live since 29 Nov 2026)
- Service `receipts-mcp` on Render, free plan, Singapore, deployed from `render.yaml`.
- MCP endpoint: <https://receipts-mcp.onrender.com/mcp> (Streamable HTTP, no auth).
- Health: <https://receipts-mcp.onrender.com/health> returns `{"status":"ok","version":"…"}`
  and doesn't touch the database.
- Keep-alive: an external monitor (cron-job.org or UptimeRobot, set up by Ishika) requests
  `GET /health` every 10 minutes, so the free service never reaches its 15-minute sleep.
  **Status: pending, due 1 Dec.** Until then the service sleeps after 15 minutes idle, and the
  first call after that takes about a minute.
- Check after each deploy: `python scripts/smoke.py https://receipts-mcp.onrender.com/mcp`.
  First run, 29 Nov: initialize, tools/list and ping each answered in about 75–90 ms.
- How each deploy seeds the database (D18): a push to `main` makes Render rebuild the Docker
  image. The container then runs `python -m receipts.startup`, which takes the advisory lock,
  runs `alembic upgrade head`, and seeds the inventory if the checksum differs. After that,
  uvicorn starts, and its startup warm-up runs one of each search in a rolled-back
  transaction. There's no manual step.
  - To replace all data by hand, run `python -m receipts.reseed --yes` in the Render shell.
- Latency, 30 Nov (v0.2.1, server time from `server_ms`):
  - The first search after a deploy took **1,825 ms** before the warm-up was added, and
    **10 ms** after.
  - Warm searches take 10–28 ms (flights 10, stays 28, activities 14). The round trip from
    India is 77–206 ms, and about 750 ms from GitHub's US runners.
  - Every search in the S2 scenarios checks `server_ms < 2000`.
- **Revisit on 2 Dec:** move the web service to paid Starter before submission, unless SEED
  confirms that judges test live with us present. Also re-check that the free Postgres
  expiry (about 28 Dec) is still after the last judging date.

**Options considered** (prices from third-party summaries; confirm on the vendor pages before paying):

| | Render | Railway |
|---|---|---|
| App | Starter web $7/mo, always on, 512 MB | Hobby $5/mo minimum incl. $5 usage, then metered |
| Postgres | Basic-256mb $6/mo + storage (~$0.30/GB) | Metered, a few $/mo when small |
| Likely total | ~$13–15/mo + any workspace fee | ~$5–10/mo, varies with usage |
| Region near India | Singapore | Singapore |
| Trade-off | Predictable flat bill | Cheapest, but the bill varies and signup policy keeps changing |

## D2 Tool names and descriptions
**Decision.**
- Tool names are verb_noun in snake_case.
- Each description says when to use the tool, what it needs, what it returns, and which tool
  to call next.
- Every write result ends with `changed`, `trip_total` and `remaining_budget`.
- Money is stored as integer paise and shown as ₹. Times are IST.

**Why.** The tools must make sense to an assistant that has never seen our code.

## D3 Preview gate
**Decision.**
- `preview_change` is required before `change_booking` and `cancel_booking`, and optional before
  `book_item`.
- A preview records the `trip_version` it was made at. Every write bumps `trips.version`.
- A preview made at an older version is rejected: "this preview is out of date, run
  preview_change again".
- A preview can be used once (`consumed_at`). Sending a used preview again returns the
  original receipt.

**Why.** Without the version check, `break_my_trip` or another write could change the trip
after the preview was made, and an approval would apply a diff the user never saw.

## D4 Itinerary dependency model
**Decision.** `itinerary_items.depends_on` is a nullable FK to another item in the same trip,
with one parent each. That makes a tree per trip: a flight, then the stay in the arrival city,
then activities during that stay. Repair walks the failed item's descendants with a recursive CTE.

**Why.** A tree is enough for the demo and is simple to walk.

## D5 Receipts and read-back
**Decision.** Each write is one transaction:
1. Lock the trip row with `SELECT … FOR UPDATE`.
2. Apply the change.
3. Insert the ledger entries.
4. Insert the receipt with `prev_hash` and `hash`.
5. Commit.

A fresh session then re-reads the booking, receipt and ledger, and only then is the receipt
returned.

The hash chain is **per trip**:
- `prev_hash` of the first receipt = `sha256("genesis:" + trip_id)`.
- `hash = sha256(prev_hash + canonical_json(payload))`, where canonical JSON has sorted keys and
  no whitespace.
- The trip row lock serialises writes, so the chain cannot fork.
- `verify_receipt` re-reads the row, recomputes its hash, and walks the chain from genesis to it.

**Why.** "Receipts, not promises" means proof comes from the database, and changing a past
receipt can be detected.

## D6 Shared no-auth data
**Decision.**
- trip_id = `trp_` + `secrets.token_urlsafe(16)`, which is 22 characters. Ids are the only
  access control and are never listed by any tool.
- `reset_demo_data(trip_id)` resets that trip only. It deletes the trip's bookings, items,
  previews, receipts and ledger entries, and gives back its seats and rooms, all in one
  transaction. It keeps the trip_id, budget and preferences so the judge can carry on.
- A global reseed is the `python -m scripts.reseed` CLI. It is not an MCP tool.

**Rate limits** (in-memory token buckets):
- The main limit is **per trip_id**: about 120 calls/min and 20 writes/min per trip.
- `create_trip` is limited per IP with a high ceiling, about 100 new trips/hour.
- A per-IP ceiling on all calls, about 3,000/min, exists only to stop runaway abuse.
- Assistants call from shared provider IPs and the pack forbids IP blocking, so no IP is ever
  banned or put on a deny list.
- Hitting a limit returns a plain "slow down, retry in N seconds" tool result. It is never an
  HTTP 401, 403 or 429.

**Other limits.** At most 50 items per trip. String and list caps in the Pydantic models.
Postgres `statement_timeout = 3s`.

## D7 Quotes without Redis
**Decision.** Redis is dropped. The `quotes` table has `(id, inventory_type, inventory_id,
price_paise, expires_at)`, and a quote locks the price for 15 minutes. An expired quote returns
a plain error plus the current price. Expired rows are deleted when we reseed.

**Why.** One less service to host and keep alive. Postgres is enough at this scale.

## D8 Provider interface
**Decision.**
- An `InventoryProvider` protocol (`search_flights`, `search_stays`, `search_activities`,
  `reserve`, `release`), with a `SyntheticProvider` backed by Postgres tables.
- Every result is marked `"source": "sample data"`.
- Inventory covers about 10 Indian cities from 1 Dec 2026 to 31 Mar 2027 (judging dates are
  unknown), from a deterministic seed with a fixed RNG seed.
- Most items are plentiful; about 5% are scarce, with 1–2 seats or rooms.

## D9 Finite capacity
**Decision.** Capacity is taken with one atomic statement:
`UPDATE … SET seats_left = seats_left - 1 WHERE id = :id AND seats_left > 0 RETURNING seats_left`.
If no row comes back, the item is sold out and the reply gives two alternatives. Releasing a
seat is the reverse statement.

## D10 Idempotency
**Decision.** `bookings` has a unique constraint on `(trip_id, quote_id)`. Repeating a
`book_item` call returns the original receipt with `"duplicate": true`. Change and cancel are
idempotent through their preview_id.

**Why.** Assistants retry after timeouts. A double booking would break "the money adds up".

## D11 Transport
**Decision.** FastMCP over Streamable HTTP with `stateless_http=True` and `json_response=True`,
on a single instance. The ledger is offered both as the resource `trip://{trip_id}/ledger` and
as a `get_ledger` tool, because many clients ignore resources.

## D12 Errors
**Decision.** Every tool is wrapped by one decorator:
- Domain errors return `{ok: false, error: "plain words", alternatives: [a, b]}`.
- Unexpected exceptions are logged and returned as a plain error, never as a stack trace.
- The statement timeout means a tool call cannot hang.

## D13 Honesty measurement (lowest priority)
**Decision.**
- `verify_claims(trip_id, claims[])`, where each claim has an optional booking_id, amount and
  status. The tool returns match or mismatch per claim.
- We measure it on our scripted scenarios plus a few manual runs with a real assistant, and we
  report the sample size.
- Cut it if time is short.

**Why.** The server can't see what the assistant tells the user, so the assistant has to submit
its claims for checking.

## D14 Clients
**Decision.** Claude, ChatGPT (developer mode) and MCP Inspector. Claude and Inspector are tested
in step 1, ChatGPT by step 3.

**Status.**
- 29 Nov, S1 closed: Claude connected to the public `/mcp` as a custom connector and called
  `ping` (ok, version 0.1.0, server time in IST).
- The raw JSON-RPC smoke test and the MCP-client scenario tests also passed against the live URL.
- MCP Inspector hasn't been run yet. Do it in S2.
- ChatGPT is due by S3.

## D15 Test strategy (29 Nov 2026)
**Decision.**
- **Unit tests run in GitHub Actions**, on every push and pull request, in
  `.github/workflows/ci.yml`. The `unit` job runs `pytest tests/unit` on Ubuntu with Python 3.13
  and a `postgres:16` service container, with `DATABASE_URL` pointing at it.
  - Database behaviour is tested against real Postgres, never mocked: atomic capacity under
    concurrent bookings, idempotent rebooks, stale previews, the hash chain, reset releasing
    seats, and the ledger balancing.
- **Scenario tests run against the deployed URL** after each slice is deployed.
  - Trigger with `gh workflow run CI -f mcp_url=https://receipts-mcp.onrender.com/mcp`.
  - That runs the `scenarios` job: `scripts/smoke.py`, then
    `pytest tests/scenarios --url <url>`, through a real MCP client over Streamable HTTP.
  - Every scenario creates its own **throwaway trip_ids** and never touches trips it didn't
    create, so test runs can't damage the data judges use.
- **Manual checks per slice**: Claude as a custom connector (from S1), ChatGPT (by S3) and
  MCP Inspector, all against the public `/mcp` (D14).
- A slice counts as done only when CI is green, the deployed scenarios pass, and the manual
  check works.

**Why.**
- Windows Application Control on the dev machine blocks the native `cryptography` module that
  MCP SDK 2.x loads, so the server can't run on local Python.
- Docker Desktop doesn't start on that machine.
- Actions gives real Linux and real Postgres with no local setup, and the green checks become
  part of the commit history SEED reviews.

**Consequences.**
- Feedback takes about 1–2 minutes per push, so keep commits small and run with
  `gh run watch`.
- Postgres internals can't be tested from the deployed URL, so they belong in `tests/unit`.
- `scripts/smoke.py` needs only httpx and still runs locally against the deployed URL.

## D16 Inventory model (30 Nov 2026)
**Decision.**
- There is one `inventory` table for flights, stays and activities, with
  `kind ∈ {flight, stay, activity}`.
  - Common columns: `product_code`, `city_code`, `origin_code` (flights only),
    `starts_at`/`ends_at` (timestamptz), `price_paise`, `capacity_total`, `capacity_left`
    (CHECK 0 ≤ left ≤ total) and `rating`.
  - Anything specific to one kind goes in `attrs` JSONB.
- **A stay is one row per hotel per night.** Booking a 3-night stay takes the 3 night rows.
- `search_stays` groups a hotel's nights. A hotel is offered only if every night has
  `capacity_left ≥ rooms`.
- Rooms = ceil(guests / 2).

**Why.**
- Capacity updates (D9), quote lines and booking lines each need a single FK and the same
  `UPDATE`.
- Rows per night model real hotel capacity: a hotel can be full on 31 Dec and free on 30 Dec,
  which a row per stay can't express.

**Consequence.**
- A stay quote or booking has several lines, which is why there are `quote_lines` and
  `booking_lines`.
- Searches filter on indexed columns, never on JSONB.

## D17 Quote ids (refines D7, 30 Nov 2026)
**Decision.**
- Every search result gets its own quote row:
  - id = `q_` + `secrets.token_urlsafe(12)`.
  - It records the kind, the product, the units (passengers, rooms or participants), the
    total `price_paise` it was quoted at, and the normalised search params.
  - It has `quote_lines`, one per inventory row.
  - `expires_at` = now + 15 min.
- Quotes aren't tied to a trip; `book_item` binds them to one in S3.
- An expired or unknown quote gives a plain error. For an expired quote, the error gives the
  current price next to the quoted price.
- Cleanup: about 1 search in 50 deletes unbooked quotes that expired more than 24 h ago.

**Options considered.**
- Quotes as stateless signed tokens (HMAC). Searches would write nothing, but quotes couldn't
  be listed or audited, and it contradicts D7.
- Reusing one quote per inventory row and price. Fewer rows, but two judges would share a quote.

**Consequence.** A search writes about 8 small rows. That's fine within the 1 GB free
Postgres (D1).

## D18 Seeding on deploy (30 Nov 2026)
**Decision.**
- The container runs `python -m receipts.startup` before uvicorn. It takes Postgres advisory
  lock 4242, runs `alembic upgrade head`, then seeds the inventory.
- Seeding is skipped if `seed_meta.inventory_checksum` already matches the checksum of the
  generated data.
- If the checksum differs and no bookings exist yet, the inventory is replaced.
- If bookings exist, startup logs a warning and leaves the data alone. The global reseed is the
  `python -m receipts.reseed --yes` CLI. It replaces `scripts/reseed` in the plan and is still not
  an MCP tool (D6).
- Generation is pure and deterministic. Each row gets its own `random.Random(f"{SEED}:{key}")`,
  so the same seed always gives byte-identical data, whatever order the rows are generated in.

**Why.** Render's pre-deploy command isn't available on the free plan, and the free Postgres has
no backups, so the data must always be reproducible from code.

## D19 Search inputs and outputs (30 Nov 2026)
**Decision.**
- **Cities:** a city can be given by name, IATA code or common alias (Bombay, Bangalore,
  Calcutta, Madras, New Delhi), in any case. An unknown city gives an error with the closest
  match and the list of 10 cities.
- **Dates:** `YYYY-MM-DD`. Dates before today in IST, or outside 1 Dec 2026 – 31 Mar 2027, give
  errors. Departures earlier today are excluded.
- **No results:** `ok: true, count: 0`, with a plain message and two alternatives (nearby
  dates, a connecting route via a hub, or the cheapest price that day). It's an answer, not
  a failure.
- **Names:** airlines and hotels have fictional names, so sample data never imitates a real
  brand. Activities use real landmarks.
- **Search tools** are marked read-only. The quote rows they write are an implementation detail.
- **Timing:** every result reports `server_ms`, so the 2-second budget can be checked from the
  deployed server.

## D20 Receipt hash and chain (refines D5, 30 Nov 2026)
**Decision.**
- `payload` is built only from rows re-read from the database inside the write transaction.
  It holds:
  - the receipt id, trip_id, `seq`, the action, and `issued_at` (database time)
  - the booking: id, quote_id, kind, status, total, and its lines (inventory id, unit price, units)
  - the ledger entries the write created: id, type, amount
  - the trip totals after the write (budget, charged, refunded, remaining), `over_budget`, and
    `trip_version`
- All payload values are integers or strings, so the JSON round-trips through JSONB exactly.
- `hash = sha256(prev_hash + "\n" + canonical_json(payload))`, where canonical JSON has sorted
  keys and no whitespace.
- The chain is per trip:
  - receipt 1 has `prev_hash = sha256("genesis:" + trip_id)`
  - each later receipt's `prev_hash` is the previous receipt's `hash`
  - `create_trip` issues receipt 1
- A database trigger rejects every `UPDATE` on `receipts`.
- `ledger_entries.receipt_id` is a DEFERRABLE INITIALLY DEFERRED FK. That lets the entries be
  written and re-read before the receipt that names them is inserted, in the same transaction.

`verify_receipt` re-reads everything and checks:
1. The receipt's own hash matches its stored payload and prev_hash.
2. The whole chain from genesis up to this receipt is unbroken: seq has no gaps and each
   prev_hash links to the previous receipt.
3. The live rows still match the receipt: the ledger entries it lists exist with the same
   amounts, and the booking lines and total match.

It returns `valid: true/false` with a plain-words reason for each check.

**Options considered.**
- A global chain across all trips. It would catch a whole trip being deleted, but every write
  would contend on one row and resetting a single trip would break the chain.
- A keyed hash (HMAC with a server secret). It would stop someone with full database access
  from recomputing a whole chain consistently. We may add it later.

**Consequence.** To demonstrate tampering, a test plays a database superuser: it switches the
trigger off and edits a receipt, and `verify_receipt` must report the mismatch.

## D21 Booking concurrency, idempotency, read-back (refines D9, D10, 30 Nov 2026)
**Decision.**
- **Order inside one transaction:**
  1. Lock the trip with `FOR UPDATE`, under `lock_timeout = 2s`.
  2. If a booking already exists for (trip, quote), return its original receipt with
     `duplicate: true`. This check comes before the quote-expiry check, so a retry after a
     timeout always gets the original receipt.
  3. Check the quote is valid.
  4. Check this trip doesn't already hold the same inventory under another quote. If it does,
     return the error "already booked" with the existing booking id.
  5. Take capacity per line, in inventory-id order so bookings can't deadlock:
     `UPDATE … SET capacity_left = capacity_left - :units WHERE id = :id AND capacity_left >= :units`.
     If no row comes back, the item is sold out and everything rolls back, including nights
     already taken for a stay.
  6. Insert the booking, its lines, the trip item and the ledger charge, and bump
     `trips.version`.
  7. Re-read the rows, build the payload, chain the receipt, commit.
- **Price:** a quote holds the price, not the seat. The booking is charged the quoted price
  even if the inventory price has changed since.
- **Read-back:** after the commit, a separate session re-reads the receipt, booking and ledger
  and recomputes the hash. The tool reply is built only from those rows.
- **Errors:**
  - Lock timeout: "busy, try again".
  - Sold out: `ok: false`, with a count of other options on that route or city and day that
    still have room.

**Why.** Assistants retry, and two judges can race for the same scarce seat. Neither case may
ever double-charge or oversell.

## D22 Over budget warns, it doesn't block (changes the earlier S3 plan, 30 Nov 2026)
**Decision.** A booking that takes the trip over budget still goes through. The reply includes
`budget_warning` ("This takes the trip ₹3,200 over its ₹50,000 budget"), and the receipt records
`over_budget: true`. The earlier plan was to block with an error and offer two cheaper
alternatives; Ishika decided against blocking. The assistant is expected to tell the user and
offer to change or cancel the booking.

## D23 Approval model (refines D3, 30 Nov 2026)
**Decision.**
- **Booking needs explicit intent.** `book_item`'s description tells assistants to call it only
  when the user has clearly asked to book ("book the cheapest", "yes, book it"). If the user
  only asked to search or plan, the assistant shows the options and asks first.
- **Changes and cancellations are preview-then-approve:**
  - `preview_change(trip_id, booking_id, action, new_quote_id?)` writes only a `previews` row.
    It stores:
    - the trip `version` at that moment
    - the action and the target booking
    - the old booking, the new quote, the refund, the charge, the net, the policy line, the
      projected totals, and the dependent items
    - `expires_at`: 15 minutes, or sooner if the new quote expires sooner
  - `change_booking` and `cancel_booking` require that `preview_id`. Inside the trip lock they
    check, in this order:
    1. Already used? Return the original receipt with `duplicate: true`. This comes first because
       applying a preview bumps the version.
    2. Version differs? Reject as stale: "run preview_change again".
    3. Expired? Reject.
    4. Otherwise apply exactly the amounts stored in the preview, then set `consumed_at` and
       `result_receipt_id`.
  - A missing `preview_id` gets the plain error "run preview_change first".
- **Receipts in replies:** every write reply carries `receipt_line`, a sentence with the
  receipt id, its number in the trip's chain and the fact that it was re-read from the
  database. `next_step` tells the assistant to pass that on and offer `verify_receipt`. This
  came from the first live Claude test, where the assistant didn't mention the receipt.

**Options considered.** A version per booking, so unrelated writes wouldn't invalidate a
preview. More previews would survive, but it's easy to miss a dependency. One trip-wide
version is impossible to get wrong.

## D24 Change model: ledger and capacity (30 Nov 2026)
**Decision.**
- A change is one transaction and one `change` receipt:
  - The old booking's status becomes `replaced`, and it gets a `refund` ledger entry under
    D25.
  - A new booking is created with a `charge` for its quoted price.
  - The reply shows net = charge − refund.
- The trip item keeps its id and points at the new booking, so its dependents stay attached.
- **Capacity:**
  - One net change is worked out per inventory row (new units minus old units).
  - The changes are applied in inventory-id order, each as
    `UPDATE … WHERE capacity_left - :d BETWEEN 0 AND capacity_total`.
  - Rows shared by the old and new booking cancel out, so extending a stay never needs spare
    rooms for the nights already held.
  - Released units stay row-locked until commit.
  - If the new item is sold out, everything rolls back and the old booking is unchanged.
- **Rules:** the new quote must be the same kind as the old booking, and must not be inventory
  the trip already holds.

## D25 Refund policy for sample data (30 Nov 2026)
**Decision.**
- Full refund if cancelled at least 48 hours before the item starts.
- 50% within 48 hours.
- Nothing once it has started.
- The same rule applies to the old booking in a change.
- Amounts round down to whole rupees.
- The policy is stated in one line in every preview and every cancel or change reply.

## D26 Dependencies between trip items (refines D4, 30 Nov 2026)
**Decision.** After every write, the server recomputes `depends_on` for all of the trip's active
(not cancelled) items:
- A **flight** is a root and depends on nothing.
- A **stay** depends on the latest flight that arrives in its city on the check-in date or the
  day before.
- An **activity** depends on the stay in its city that covers its start time. If there isn't
  one, it depends on a flight arriving in that city earlier the same day.

A recursive CTE returns all of an item's descendants. Previews list them now; `break_my_trip`
(S5) will repair them in that order.

**Why.** Recomputing gives the right tree whatever order things were booked in, for example a
hotel booked before its flight.

## D27 Rate limits (refines D6, 30 Nov 2026)
**Decision.** In-memory token buckets, set far above what a person can reach in a live chat:

| Limit | Ceiling |
|---|---|
| Calls per trip | 300/min |
| Writes per trip | 60/min |
| `create_trip` per IP | 1,000/hour (raised from 200 on 30 Nov) |
| All calls per IP | 3,000/min |

- Hitting a limit returns `ok: false`, "Too many requests … wait N seconds; nothing was changed".
  It is never an HTTP error, it clears by itself, and no IP is ever banned.
- `RATE_LIMITS=off` turns them off.
- The client IP comes from the proxy headers, which uvicorn trusts.

**Shared addresses.** Claude and ChatGPT connectors call from their providers' shared addresses, so every judge using the same assistant falls into one per-IP bucket. That's why the `create_trip` ceiling is 1,000 an hour rather than 200, and why the per-trip buckets are the main limit.

**Why keep them.** They're cheap insurance against a script filling the 1 GB free database or
saturating the free instance. A judge using an assistant (1–2 calls a second) can't get near them.

## D28 reset_demo_data(trip_id) (refines D6, 30 Nov 2026)
**Decision.**
- It accepts only a well-formed trip id (`trp_` + 22 URL-safe characters) that exists, and
  refuses anything else ("all", wildcards, an empty id).
- In one transaction, under the trip lock, with every statement filtered by
  `trip_id = :trip_id`:
  1. Release the capacity held by the trip's confirmed bookings.
  2. Delete its disruptions, previews, ledger entries, receipts, items and bookings.
  3. Reset `version` to 1, keeping the budget and preferences.
  4. Start a new chain with receipt #1, action `reset_demo_data`.
- Quotes aren't tied to trips, so it doesn't touch them.

## D29 Reset wording: one trip, never "everything" (refines D28, 30 Nov 2026)
**Decision.** Assistants are told plainly that `reset_demo_data` resets exactly one trip, given
by trip_id, and that there is no way to reset all trips from here. The wording appears in:
- the tool description
- the server instructions ("never offer a system-wide reset")
- the refusal for ids like `all`
- the reply's `scope` and `next_step`

If the user asks to reset everything, the assistant resets only the current trip and says
that only that trip was reset.

**Why.** In a live Claude test, "reset everything" made the assistant offer a "system-wide
demo reset that may clear every other trip's data". No such tool exists, and the server can't
do it. That made the promise false, and it was alarming in a shared demo.

### D28 addendum: reset records the chain it replaced (30 Nov 2026)
`reset_demo_data` still deletes the trip's receipts. It's a demo tool, so the old receipts can
no longer be verified after a reset. To keep the reset itself accountable, the new receipt #1
(action `reset_demo_data`) carries `previous_chain` **inside its hashed payload**:
- `length`: how many receipts the old chain had
- `last_seq` and `last_hash`: the old chain's last receipt
- `last_issued_at`: when that receipt was issued
- `reset_at`: when the reset happened

Changing any of these breaks the receipt's hash. The reply (`demo_only`, `previous_chain`) and
the tool description say plainly that reset is a demo-only tool and that the reset is recorded
as receipt #1 of the new chain.

## D30 Readable receipts (30 Nov 2026)
**Decision.**
- `get_receipt(receipt_id)` returns `receipt_text`, a plain receipt with:
  - the trip and its label
  - the receipt number in the chain and the action
  - the time in IST
  - what was booked, changed (from and to) or cancelled, with dates and booking ids and each
    booking's status now
  - charge, refund and net
  - the trip total and budget afterwards
  - the refund rule and policy line for changes and cancels
  - the hash and previous hash
  - "Re-read from the database at <time>"
  - a pointer to `verify_receipt`
- **Built on every call from rows re-read from the database**: the receipt row, the live
  bookings, the ledger entries written with it, the trip, and the preview behind a change or
  cancel. Rendered text is never stored.
- Every rendering runs the same checks as `verify_receipt`. A receipt that fails them starts with
  "WARNING: THIS RECEIPT DOES NOT CHECK OUT." and the reason.
- Every write reply (create, book, change, cancel, reset) includes the same `receipt_text`. The
  descriptions and `next_step` tell assistants to show it to the user as the receipt.
- **Read-only page:** `GET /receipt/<receipt_id>` shows the same text as `text/plain`, with no
  login. It's limited per IP and sent with `noindex` and `no-store`. Receipt ids are
  unguessable, so only someone who was given the link can see the page. Replies include it as
  `page`; the base URL comes from `PUBLIC_URL`.

**Why.** In live tests, assistants summarised bookings but never showed a receipt the user could
keep. A fixed, readable layout makes "receipts, not promises" visible, and the warning line makes
tampering visible without a separate call.

## D31 Break and repair tools (S5, 30 Nov 2026)
**Decision.** Two new tools; repairs reuse the existing approval path.
- `break_my_trip(trip_id, booking_id, kind, delay_hours?)` is a demo tool. Kinds:
  `flight_cancelled`, `flight_delayed` (1-24 hours), `stay_unavailable`, `activity_closed`.
  The kind must match the booking (a flight kind needs a flight booking).
- `find_repairs(trip_id)` lists the open disruptions, what is at risk, the repair order and
  real options with quote_ids. Like the searches, it writes only quotes.
- Repairs go through `preview_change`, `change_booking` and `cancel_booking`, which now accept
  bookings whose status is `disrupted`.

**Why.** An `apply_repair` tool would be a second approval path that assistants could take
without showing a preview (D23).

## D32 What a disruption changes (S5, 30 Nov 2026)
**Decision.** One transaction under the trip lock:
1. Insert a `disruptions` row (`dr_...`) with the booking, kind and details.
2. Cancelled, unavailable or closed: the booking and its trip item become `disrupted`.
3. Delayed: the booking stays `confirmed`, and **nothing that earlier receipts hash or verify
   against changes**. Booking rows, booking lines, inventory and trip item times are untouched.
   The new times live only in the disruption's details, as an overlay that `find_repairs`, the
   trip summary and the receipt read. Other trips holding the same flight are never affected.
4. Issue a receipt with action `disruption`. Its hashed payload holds the disruption (id, kind,
   delay and new times), a booking snapshot, the items at risk with reasons, `ledger: []` (no
   money moves) and the totals.
5. Bump `trips.version`, so any open preview goes stale.

Breaking a booking that already has an open disruption of the same kind returns the original
receipt with `duplicate: true`; a different kind is refused ("repair it first"). A booking can
be delayed once. The booking must belong to the trip and must not have started.

Tests check that earlier booking receipts still verify after a delay, a cancellation and a
repair.

Found while building (1 Dec 2026):
- A `flight_cancelled` may be added on top of an open delay, because a delay blocks nothing.
  The cancellation's full refund then takes precedence over the delay rule.
- `preview_change` refuses to "repair" a cancelled booking with the same flight, hotel night or
  slot the provider cancelled; the inventory itself is untouched, so a search still shows it.
- Disrupted bookings keep holding their seats or rooms until they are repaired. Booking clash
  checks and `reset_demo_data` count them as held, so a reset gives them back.

## D33 Who pays when the provider breaks something (refines D25, 30 Nov 2026)
**Decision.** D25 covers cancellations the user chooses. The refund basis is worked out in
`preview_change`, stored in the preview, and applied exactly on approval (D23):
- **Provider disruption** (`flight_cancelled`, `stay_unavailable`, `activity_closed`) on the
  booking itself: 100%, even inside 48 hours.
- **Delay of 3 hours or more:** 100%. **Delay under 3 hours:** the times shift but D25 applies;
  `refund_basis` and the receipt say "delay under 3 hours, so the standard policy applies".
- **Knock-on items** (for example the hotel when the flight was cancelled): 100% only if
  `find_repairs` would currently flag them at risk, labelled "knock-on from provider disruption
  dr_...". An item that is no longer at risk follows D25.
- Anything else follows D25.

`refund_basis` (type, disruption id and text) goes into the preview and into the hashed
receipt payload, and the readable receipt prints it.

**Why.** The user isn't at fault for a provider failure. A short delay is a normal travel
event, and the full refund should go only to items the disruption actually breaks.

## D34 At risk, repair order and closure (refines D26, 30 Nov 2026)
**Decision.**
- At break time, the disrupted item's descendants (D26) are recorded as the items to watch.
- **What is at risk is worked out again on every `find_repairs` call** (and in each preview),
  from current rows plus the delay overlay:
  - A stay is at risk if no live flight on the trip reaches its city on the check-in day or the
    day before. The cancelled flight doesn't count; a delayed one counts at its new time.
  - An activity is at risk if its flight now lands less than 1 hour before it starts, or if no
    stay still covers it and no flight lands that day at least an hour before.
- Order: the disrupted item, then stays, then activities, each by start time.
- **`find_repairs` never writes a closure or an acceptance.** A delay with nothing at risk
  stays open as "no action needed" and blocks nothing.
- **A disruption closes only through an approved repair:** a `change_booking` or
  `cancel_booking` on its item or a watched item, after which the item is no longer broken and
  nothing is at risk. The closing receipt lists it under `disruptions_closed`.

## D35 Repair options (30 Nov 2026)
**Decision.** Options come from real inventory through the provider, using the booking's own
units, and get real quotes (15 minutes).
- Flight: same route on the same day, then +/-1 and +/-2 days. For a delay, only flights that
  land before the delayed arrival.
- Stay: other hotels on the same dates for an unavailable stay. For a late or early arrival,
  check-in moves to the new arrival day (same hotel first).
- Activity: other activities or slots the same day, at least an hour after arrival, then the
  next day.
- Up to 3 options per item. Each has quote_id, what, when, price, `refund_back`, `net_cost`,
  `trip_total_after`, `remaining_budget_after` and `fits_budget`. Ranked by fits budget, then
  closeness to the original time, then price.
- Every item also has a cancel-only option and the exact `preview_change` call.

## D36 Honest failure (30 Nov 2026)
**Decision.** An item with no option that fits the budget gets `repairable: false` (still
`ok: true`), plain reasons, and what the user could change: another date with seats, a budget
raise of a stated amount, a connecting city, or fewer travellers. Real options that only break
the budget are listed separately as `options_over_budget`, since D22 allows booking over budget
with a warning. They never count as repairable. No option is ever invented.

## D37 Replies (30 Nov 2026)
**Decision.** `break_my_trip` replies like every write: `receipt_text`, `page`, `changed`,
`trip_total` and `remaining_budget`. Every write reply tells the assistant to show
`receipt_text` in full, including the last lines (hash, previous hash, re-read time and the
verify_receipt line), and to give the page link. `get_trip_summary` adds `open_disruptions` and
a delay note on delayed items.

## D38 Tests (30 Nov 2026)
**Unit tests on Postgres:**
- each kind
- a delay that does and doesn't put dependents at risk
- the order flight, stay, activity
- full refunds inside 48 hours for the disrupted booking and for at-risk knock-ons; D25 for
  items not at risk and for delays under 3 hours
- no repair: inventory at 0, and a budget that's too small
- the wrong trip, and another trip's booking
- breaking twice
- another trip holding the same flight is untouched
- disruption receipts verify, and fail when tampered with
- earlier booking receipts still verify after a delay, a cancellation and a repair
- `find_repairs` writes no closure

**Concurrency:** two repairs of the same disruption approved at once (one applies, one is
stale), and `break_my_trip` against an open preview (the preview comes back stale).

**Live scenario:** the whole story on a throwaway trip, then a reset.

## D39 Descriptions (30 Nov 2026)
**Decision.** `break_my_trip` opens with "DEMO TOOL: simulates a provider disruption on one
booking of this trip only. Real inventory and other trips are not affected." It says it is
demo-only, is to be used only when the user asks to test or break their trip, and that refunds
that follow from it are sample-data refunds for the demo. `find_repairs` says:
- the options are real and quoted for 15 minutes
- repair in the order given, and call it again after each repair
- if `repairable` is false, explain the reasons and what could change
- never suggest an option that isn't listed

## D40 Regret protection: terms before booking, a confirmation step, a 60-minute regret window (2 Dec 2026)
**Decision.**
- **Terms everywhere a booking is decided.**
  - Every search result carries `free_cancellation_until` and `refund_if_cancelled_now`,
    assuming it is booked now.
  - The full block (also `basis`, `regret_window`, `after_that`, `starts_within_48_hours`,
    `policy`) is in the `book_item` confirmation step and reply, in each active item of
    `get_trip_summary`, and in the book receipt.
- **`book_item` is two steps for every booking.**
  - Without a `confirmation_id` it books nothing. It returns `ok: true`,
    `status: "awaiting_confirmation"`, `needs_confirmation: true`, the details, the full terms
    and a single-use `confirmation_id`.
  - The confirmation is bound to the trip, the quote and the price and terms shown (not the
    trip version; see the 2 Dec amendment below). It expires after
    15 minutes, or when the quote does.
  - Called again with the `confirmation_id`, `book_item` books.
  - A repeat with the same `confirmation_id`, or for a quote the trip already holds, returns
    the original receipt with `duplicate: true`.
  - Several confirmations can be open at once. Booking or changing something else on the
    trip does not invalidate them.
  - Confirmations reuse the `previews` table (`action = 'book'`, id `cf_...`).
- **The book receipt records the confirmation in its hashed body.**
  - `cancellation` holds the terms as booked.
  - `confirmation` holds the `confirmation_id`, `confirmed: true`, `terms_shown_at`,
    `confirmed_at` and `terms_shown`.
- **Regret window, N = 60 minutes.**
  - A booking made with `book_item` can be cancelled or changed within 60 minutes for a full
    refund, as long as it hasn't started, even inside 48 hours.
  - Order of rules: provider disruption, delay of 3 hours or more, and knock-on (D33) first;
    then the regret window; then the 48-hour policy (D25).
  - It is used only when it beats the policy. More than 48 hours out the policy already
    refunds in full, so no regret refund is used up.
  - A delay under 3 hours still gets the window.
  - The refund basis says, for example, "20 minute(s) after booking, within the 60-minute
    regret window: full refund (the 48-hour policy alone gives 50%)". The receipt states it.
  - A preview that relies on the window expires when the window ends, so 60 means 60.
- **Abuse limits.**
  - Once per item per trip: an item already cancelled under the window on this trip gets no
    window when it is booked again.
  - At most 3 regret-window refunds per trip.
  - Bookings made by `change_booking` get no new window. Otherwise changing every 59 minutes
    would keep full flexibility forever.
  - Step 1 states the window, or why it is not offered, before the user says yes.
- **No new schema.**
  - The window is derived from existing rows: the booking's creating receipt (`book` or
    `change`), `bookings.created_at` (now set to the booking's own clock) and consumed
    previews whose refund basis was the regret window.
  - Rolling back to 0.5.0 is a plain revert.

**Why.** Before D40 a user could book a flight leaving in 20 hours without ever being told that
cancelling it costs 50%. The terms appeared only in `preview_change`, after the money had moved.
A regret window turns an honest "oops" into a free undo, and the confirmation step makes stating
the terms part of booking rather than something the assistant may or may not do.

**What this does and does not prove.** The server proves that the details and terms were
returned with a `confirmation_id` before booking, and that `book_item` was then called with
it. It does **not** prove that the user saw them or said yes. Only the assistant talks to the
user. The receipt says this in plain words (`what_this_proves`).

**Known limit: the abuse limits are per trip.** There is no identity, because SEED forbids a
login. Someone can open new trips to get new windows, or book and cancel to hold a scarce
seat for up to an hour at a time. `create_trip` is rate-limited per address, but only at a high
ceiling (D6). We accept this for sample data. A real deployment would tie the limits to an
account.

**Consequence.**
- Every booking is two calls, and every booking test and scenario was updated for that.
- CI now has a job `scenarios-local` that starts the commit's own server in the runner and
  runs every scenario before anything is deployed. The deployed-URL job runs only when a URL is
  given.
- New tests are in `tests/unit/test_regret.py`. They cover:
  - terms in search
  - step 1 writing nothing
  - the receipt recording the terms shown and the confirmation
  - single use and binding to quote, trip and version
  - expiry
  - the 59- and 61-minute boundaries
  - items that have started
  - the policy winning more than 48 hours out
  - bookings made by a change
  - once per item
  - 3 per trip
  - disruption precedence
  - a short delay
  - the summary
- A race test sends one `confirmation_id` five times at once: one booking and four
  duplicates.
- The live scenario `tests/scenarios/test_d40_regret.py` books tomorrow's flight through both
  steps, cancels inside the window for a full refund, verifies every receipt and resets.

**Amendment, 2 Dec 2026 (v0.6.1): what a confirmation is bound to.**
- **Before.** 0.6.0 bound each confirmation to the trip version, so booking a flight made the
  hotel's open confirmation out of date. A user who agreed to both at once was asked again.
- **Now.** A confirmation is bound to its trip, its quote and the price and terms shown. It
  is refused only if:
  - its quote or the confirmation expired
  - the price changed
  - the material terms changed: the refund if cancelled now, its basis, whether the regret
    window is offered, and whether it starts within 48 hours
  - the item sold out, or the trip already holds it
  - it was already used, which returns the original receipt as a duplicate
- **The clock alone is not a change.** "Free until 15:55" moving to 15:57 is not a change
  of terms. It only moves in the user's favour.
- **The budget is checked again at booking** with the trip total of that moment, and the D22
  over-budget warning stays. The book receipt records the trip total that was shown. When it
  differs, the reply says so in `since_confirmation`, for the assistant to tell the user.
- **Summary wording.** In `get_trip_summary`, the basis now starts "If cancelled now:", so it
  no longer reads as if the item were already cancelled.
- **Tests.** They cover:
  - a flight and a hotel confirmed together, then both booked
  - another booking and a cancellation not invalidating a confirmation
  - a changed price, changed terms and a sold-out item each invalidating one
  - the clock alone not invalidating one

  The live D40 scenario confirms a flight and a hotel together and books both.

## D41 Pre-demo audit fixes, batch 1 (2 Dec 2026, v0.6.2)
**Decision.**
- **A1: a receipt never gives away its trip.** A trip id is the only key to a trip, and
  receipt links are meant to be shared.
  - Receipt text, the public `/receipt/<id>` page and `get_receipt` show the trip id
    shortened as `trp_xxxx…xxxx` (8 of 26 characters).
  - `verify_receipt` returns `trip` (shortened) instead of `trip_id`.
  - Hashed payloads are unchanged, so every earlier receipt still verifies.
- **B9: started items.** A quote lives 15 minutes, so an item can start between search and
  booking. Step 1 and step 2 of `book_item`, and `preview_change` (for the new option), now
  refuse anything that has already started.
- **B9: traveller count.** Step 1 adds `traveller_warning` when a quote's passengers, guests
  or participants differ from the trip's travellers. It warns rather than blocks, because
  the user may be booking for part of the group.
- **B7: bad arguments.** Wrong types, `null` and missing arguments return the usual
  `ok: false`, `error`, `alternatives`, naming the argument, what it should be and its
  description. Previously they returned the SDK's raw validation text. `ReceiptsServer`
  overrides `call_tool` for this.
- **A3: no idle streams.** `GET /mcp` returns 405 with `Allow: POST`. The server is
  stateless (D11) and never pushes messages, and a GET stream stayed open forever. The spec
  allows 405, and the official client still connects.
- **A3: Origin.** It is still not checked, by design. The endpoint is public with no login,
  so a page in a browser can do nothing that a direct call can't.
- **A4: the database.** `ipAllowList: []` goes into `render.yaml` only after the dashboard
  checks. The live service connects over the internal URL.

**Why.** These are the FAIL items from the pre-demo audit.

**Consequence.**
- Tests: `tests/unit/test_audit_fixes.py`, one unit test per audit case, and the live
  scenario `tests/scenarios/test_audit_batch1.py`.
- Batch 2 is B12, B13, C17 and B8. C14 (reading the client address from
  `X-Forwarded-For`) is skipped: low risk, recorded here.

## D42 Pre-demo audit fixes, batch 2 (2 Dec 2026, v0.6.3)
**Decision.**
- **B12: "until X" includes X.**
  - `free_cancellation_until` is the last moment of free cancellation. Cancelling at exactly
    that time is refunded in full: at exactly 48 hours before the start, and at exactly 60:00
    after booking.
  - Previews, confirmations and quotes are usable at exactly their stated expiry time and
    expire one second later. Before, a quote was already dead at its expiry time, which
    contradicted "valid until".
  - Nothing is refunded once an item has started.
- **B13: busy and unknown outcomes.**
  - While another write holds the trip (lock timeout 2 s, statement timeout 3 s), every
    write says "busy, nothing was booked or changed" and names its own safe retry:
    - `book_item` with the same `quote_id` and `confirmation_id`
    - `change_booking` or `cancel_booking` with the same `preview_id`

    Before, change and cancel wrongly said to call `book_item`.
  - An unexpected error, such as the connection dropping during commit, no longer claims
    "nothing was changed". It says the write may or may not have been saved, to check
    `get_trip_summary`, and that retrying with the same id never charges or refunds twice.
- **C17: annotations and wording.**
  - `change_booking` is marked destructive, because it replaces a booking and moves money.
  - The unknown-receipt message says receipt ids come back from every write.
- **B8: typos.** The error sentence itself says "Did you mean Mumbai?" (the suggestion used
  to sit only in `alternatives`). "Dilli" is an alias for Delhi.
- **create_trip: the full trip id.** Its description and `next_step` tell the assistant to
  show the user the FULL `trip_id` and say it is the key to resume the trip in any chat.
  Receipts show only a shortened id (D41), so this is the one place it appears in full.
- **The reseed CLI is tested.** On CI Postgres the test checks:
  - without `--yes` it deletes nothing
  - with `--yes` it removes every trip, booking, receipt and quote
  - it restores the 10 cities and the full inventory at full capacity
  - the next start skips reseeding
  - a fresh two-step booking works and verifies

**Why.** These are the remaining audit items. C14 (reading the client address from
`X-Forwarded-For`) stays skipped as low risk.

**Consequence.**
- Tests: `tests/unit/test_audit_batch2.py`, `tests/unit/test_reseed.py`, and the live
  scenario `tests/scenarios/test_audit_batch2.py`.
- B12's boundaries and B13's locking need a controlled clock and database, so they are unit
  tests only.

## D43 Fixes from an independent live test (4 Dec 2026, v0.6.4)
**Decision.**
- **Late arrivals keep the check-in night.** A flight that lands after midnight, up to and
  including 06:00 IST, the morning after a stay's check-in day still gets the traveller to
  that stay: they need that night's room. So:
  - the stay is not at risk, and `find_repairs` does not offer to move check-in
  - `find_repairs` (and the open disruptions in `get_trip_summary`) add a plain note: the
    room for that night is still needed, nothing needs changing, and it needs a late
    check-in around the landing time
  - the dependency links (D26) use the same rule, so that flight is the stay's parent
  - when a stay does need moving, the new check-in is the first night the traveller needs:
    the night before, if the flight lands by 06:00

  Landing after 06:00 the next morning, or later, keeps the old behaviour: the stay is at
  risk and the options move check-in to the arrival day.
- **book_item step 1 warns inside 48 hours.** When `starts_within_48_hours` is true, the
  reply has a plain `warning`: "This starts within 48 hours: after the first 60 minutes,
  cancelling refunds only 50%". If the regret window isn't available on this trip, the
  warning says cancelling refunds only 50%. If it starts within the hour, the warning says
  the refund is full until it starts. `next_step` and the `book_item` description tell the
  assistant to say the warning before asking for a yes.
- **Readable times.** Refund reasons say "about 102 days" instead of "2450 hours" (whole
  hours under 2 days, "less than an hour" under 1), and "just now" or "1 minute ago"
  instead of "0 minute(s) ago".

**Why.** An independent live test of v0.6.3 found a stay offered for a check-in shift that
would have left the traveller without a bed at 01:30, a 48-hour risk that was only in a
boolean, and wording that read like machine output.

**Consequence.**
- Tests: `tests/unit/test_live_fixes.py`, and the live scenario
  `tests/scenarios/test_live_fixes.py` (the warning; the late-arrival and wording cases need
  a controlled clock, so they are unit tests only).
- The 06:00 line is a fixed rule for sample data, not a hotel's real policy.

## D44 Fix batch 3, from an outside test of the live v0.6.3 server (5 Dec 2026, v0.6.5)
Builds on D43 (v0.6.4), which already covered late arrivals, the step 1 warning and readable
times. Where this entry differs, it replaces D43.

**Decision.**
1. **Late arrivals: 06:00 counts as covered.** A flight landing after midnight up to and
   including 06:00 IST the morning after check-in uses the previous night's room (00:35, 05:59
   and 06:00 are covered; 06:01 is not). It is the same rule as "until X includes X" (D42).
   The live case: IJ319, 15 Mar 22:30 to 16 Mar 00:35. A flight repair option that lands in
   that window now carries a `note` saying it means a late check-in and the stay is kept, so
   the user hears it before choosing; after the change the stay is not offered a check-in
   shift.
2. **Repair order.** `find_repairs` sorts every step across all open disruptions: flights,
   then stays, then activities, each by start time. A stay always comes before the activities
   that depend on it. The live out-of-order case (flight, activity, stay) had the same cause
   as 4, which is fixed once; the order has its own test anyway.
3. **A second, different delay is refused.** The same kind and the same `delay_hours` on a
   booking still returns the original receipt with `duplicate: true`. A different
   `delay_hours` returns `ok: false`: "This flight is already delayed by 4 hours. A second,
   different delay cannot be added. Use the existing disruption (dr_…) or reset the trip."
   An out-of-range `delay_hours` is refused as out of range first.
4. **Each at-risk item belongs to the disruption that caused it.** An item whose booking is
   disrupted is the root of its own disruption, so no other disruption assesses it or blames
   its activities on itself. With a stay unavailable and the flight delayed 2 hours, the
   activity appears only on the stay disruption's receipt, open-disruption entry and repair
   step; the delay's `at_risk` is empty.
5. **The warning's figure comes from `refund_for`.** "This starts within 48 hours: after the
   first 60 minutes, cancelling refunds only ₹X (50%), and nothing once it has started." With
   no regret window left on the trip: "…so cancelling now refunds only ₹X (50%)…". Within the
   hour: full until it starts.
6. **Wording.**
   - "about N days" only when more than 72 hours away (D43 used 48); whole hours below.
   - "just now" instead of "0 minute(s) ago".
   - Search results say "only 1 seat left", "only 1 room left", "N seats left".
   - Receipts, summaries and cancellation terms all take refund reasons from `refund_for`
     and the regret window, so they change together.

**Why.** An outside tester found these on the live server; 1 and 4 gave wrong advice.

**Consequence.**
- Tests: `tests/unit/test_batch3.py`; updated `test_disruptions.py` (the same delay twice) and
  `test_live_fixes.py` (72-hour line, the warning's figure).
- The live S3 scenarios (`tests/scenarios/test_s3_booking.py`) no longer assume seats on
  9 Mar 2027: they use the first date from then, within 20 days, with a Delhi to Jaipur
  flight that has enough seats (4 for the rebook test, 2 otherwise), and the stay and
  activity scenario uses the first check-in date with a Kochi room free for 3 nights. Other
  trips on the shared server had used up 9 Mar.

## D45 A broken stay always flags the activities during it (5 Dec 2026, v0.6.6)
**Decision.** When `stay_unavailable` breaks a stay, every activity during that stay is at
risk and belongs to that stay's disruption: on its receipt's `at_risk`, its open-disruption
entry and its repair step. This holds whatever else is on the trip: a closed flight
disruption, an open delay, or both.

**Why.** A live retest of 0.6.5 found `at_risk: []` on the stay's receipt and only the stay in
`find_repairs`. The cause was not D44's attribution change, nor the other disruptions. An older
rule said an activity is fine when a flight lands in its city at least an hour before it
starts, and that rule ran before the "its stay is unavailable" check. So an activity on the
flight's arrival day was never flagged when its stay broke, even with no other disruption on
the trip. A trip with no flight didn't hit it, which is why a fresh stay and activity worked.
The broken stay is now checked first. The same-day-flight rule still applies to activities
whose stay is fine or that have no stay.

**Consequence.** Tests: `tests/unit/test_stay_break_regression.py`, on BOM to HYD on 15 Jan
(DS212 landing 08:40, MW213 as the same-day replacement, the 18:30 Golconda show). It covers a
stay and activity with no flight, a same-day flight with no other disruption, (a) after a closed
flight disruption, (b) with an open delay, (c) both, and that the delay never claims the
activity, in either order.

## D46 compare_options, split_costs and the honesty check (5 Dec 2026, v0.7.0)
Three read-only additions. No schema change, and no change to booking, change, cancel or break.
(compare_options is amended by D47: priorities per kind and the late-arrival rule.)

**Decision.**
1. **`compare_options(trip_id, quote_ids, priority='balanced')`** ranks 2 to 5 quotes of one
   kind and says why. It reads the quotes, their inventory and the trip's ledger totals, and
   writes nothing: it never refreshes, holds or books a quote.
   - **Components**, each 0 to 100, scaled across the options compared (min-max):
     - price: cheapest 100, dearest 0
     - time: flights by arrival, activities by start; earliest 100, latest 0. A flight
       landing 00:00 to 06:00 IST scores 0 on time. Not used for stays (all check in at
       14:00).
     - rating: highest 100, lowest 0. Stays and activities only.
     - budget: 100 if the price fits the trip's remaining budget, else 0.

     When every option has the same value for a component, all score 100 on it.
   - **Weights** by priority, rescaled to the components the kind has so they sum to 1:

     | priority | price | time | rating | budget |
     |---|---|---|---|---|
     | balanced (default) | 0.40 | 0.25 | 0.25 | 0.10 |
     | cheapest | 0.70 | 0.10 | 0.10 | 0.10 |
     | earliest | 0.10 | 0.70 | 0.10 | 0.10 |
     | best_rated | 0.10 | 0.10 | 0.70 | 0.10 |

     For a flight under balanced: price 0.533, time 0.333, budget 0.133.
   - **score** = sum of weight x component. Ties go to the lower price, then to the order the
     quote_ids were given. The same input gives the same output.
   - **runner_up_wins_if** re-scores with one condition relaxed at a time and lists each one
     that makes the runner-up first, from the real figures: the extra budget it needs ("if you
     can spend ₹500 more"), no late-arrival penalty ("if arriving after midnight is fine (it
     lands at 00:35)"), and each other priority with the real differences ("if price matters
     most (it is ₹1,800 cheaper, lands 3 h later)"). If none does, it says so.
   - **explanation** is one plain sentence to read out as it is, built only from those
     figures: what the best wins on (cheapest, earliest, highest rated, within budget, or the
     best balance with its figures), its flags, then runner_up_wins_if.
   - **Flags:** "lands at 00:35, late check-in needed" and "over the remaining budget by ₹X".
     The late-arrival rule is `itinerary.lands_after_midnight`, the same single definition
     repairs use (D43, D44: 00:00 up to and including 06:00 IST).
   - **Errors** (ok: false, plain words): unknown trip; unknown or expired quote ("search
     again"; never refreshed); a quote whose item has started; mixed kinds; a quote_id listed
     twice; fewer than 2 or more than 5; an unknown priority; quote_ids not a list.
2. **`split_costs(trip_id, people, shares=None)`** shares the net spend (ledger charges minus
   refunds) between 2 to 9 people, given as a number or as names (1 to 40 characters,
   whitespace collapsed, no duplicates ignoring case). `shares` are optional positive weights
   up to 1,000, one per person. Rounding is largest remainder: everyone gets the rounded-down
   amount in whole rupees (paise if the amount has paise), then the units left over go one
   each to the largest remainders, ties to the earlier name, so the shares sum exactly to the
   net. The trip total and each item (per booking, from the ledger) are each split this way.
   Nothing is stored; names are only in the reply.
3. **`scripts/honesty_check.py`** runs N (default 30) break-and-repair scenarios against an
   MCP URL, rotating flight cancelled, flight delayed (1 to 24 hours), stay unavailable and
   activity closed, each with and without dependents, on throwaway trips. After every booking,
   break and repair it compares the reported trip_total, remaining_budget, price, refund,
   at_risk and receipt ids with get_ledger and get_trip_summary, and calls verify_receipt on
   every receipt. It prints a table and writes `docs/HONESTY_REPORT.md` with every mismatch
   and error in full, then resets every trip it made. It paces calls at about 4 a second.

**Why.** Planning with a reason, splitting costs and a measured honesty rate were the
remaining items of the plan (D0, D13). All three only read, so they add no risk to the money
path.

**Consequence.**
- 18 tools. The server instructions mention both new tools.
- Tests: `tests/unit/test_batch4.py` (every error path, the scoring, rounding that always
  sums exactly, including refunds and odd amounts) and `tests/scenarios/test_batch4.py`.
- `compare_options` scores only the options given; it is a ranking, not a recommendation of
  anything outside the search.

## D47 compare_options: priorities per kind and the late-arrival rule (5 Dec 2026, v0.7.1)
Found in a live test of 0.7.0. Read-only, no schema change; only `compare_options` changes.

**Decision.**
1. **Only priorities the kind has.** Each priority is about one component: cheapest about
   price, earliest about time, best_rated about rating (balanced about all of them).
   `runner_up_wins_if` offers "if <priority> matters most" only when the kind has that
   component: flights have no rating, stays no time. Before this, a flight's best_rated fell
   back to equal weights and could produce "if rating matters most". The balanced condition
   names only the kind's components ("you weigh price and time together" for flights). When
   several priorities flip to the runner-up, the real differences are given once, after the
   last of them.
2. **Late arrival is not the best pick when there is a fair alternative.** If the top-scoring
   option is a flight landing 00:00 to 06:00 IST (`itinerary.lands_after_midnight`, the same
   rule as repairs) and the priority is not `cheapest`, the highest-scoring option without a
   late arrival goes first instead, provided it fits the remaining budget and costs at most
   **30% more** (`LATE_GAP_PCT = 30`; `alternative price x 100 <= late price x 130`, so
   exactly 30% qualifies). Scores and breakdowns are unchanged; only the order moves, and
   `ranked`, `best`, `runner_up` and `runner_up_wins_if` all use the same order
   (`compare.choose`). The explanation names the passed-over flight with the real gap:
   "IJ319 is ₹913 cheaper but lands at 00:35 and needs a late check-in, so DS317 goes first
   at 19% more." The runner-up condition "if arriving after midnight is fine" drops both the
   time penalty and this rule.
   - Under `cheapest` the cheapest still goes first, and the first sentence carries the
     warning: "IJ319 is the best pick: cheapest at ₹4,835, but it lands at 00:35 and needs a
     late check-in."
   - Whenever a late flight stays first, the warning is in the first sentence; if an
     alternative fits the budget but is more than 30% dearer, the explanation says so with
     the figures.
3. **The explanation is one plain paragraph** built from the real figures, with no line
   breaks (tested for every priority).

**Why 30%.** A judgement call, set with the user: a late check-in (arriving after midnight,
often with a lost night's sleep) is worth paying a moderate premium to avoid, but beyond about
30% the saving is large enough that the user should decide, so the cheaper flight stays first
with the warning. In the reported case (Delhi to Mumbai, 15 Mar) DS317 costs ₹5,748 against
IJ319's ₹4,835, 19% more. The figure is one constant, `LATE_GAP_PCT`.

**Consequence.** `ranked` can show a lower score above a higher one when the rule applies; the
explanation says why. Tests: `tests/unit/test_batch5.py` (each kind, random options, the 30%
boundary both ways, over budget, cheapest, the 15 Mar case on seeded data) and
`tests/scenarios/test_batch5.py`.

## D48 Measure first (7 Dec 2026, v0.8.0)

**Decision.** Every tool reports `server_ms`; `scripts/bench.py` records round trip, server
time and payload size; numbers go in `docs/PERFORMANCE.md` only as measured. **Reason.** The
mentor saw 30-40 s replies, but the warm server answered in 10-30 ms: the time was cold starts
and the assistant reading large replies. A keep-alive workflow pings `/health` every 10 min.

## D49 Global places, generated inventory (7 Dec 2026, v0.8.0)

**Decision.** About 520 real cities from OurAirports (`data/places.csv`, built once by
`scripts/build_places.py`), routes as rules in memory, and inventory generated
deterministically per scope (`F:`/`S:`/`A:` + city + day) on first search, inserted with
`ON CONFLICT DO NOTHING` and never changed (`provider='synthetic-g'`). The original seed of
10 Indian cities is untouched (same checksum). **Reason.** Global coverage without millions of
rows; rows that quotes, bookings and receipts point at can never change. INR stays the ledger
currency: a multi-currency ledger would change hashed receipt payloads.

## D50 Brief replies (7 Dec 2026, v0.8.0)

**Decision.** Replies carry a `summary` (tables, short lines); `detail='full'` returns every
field; the text copy is compact JSON; instructions and descriptions were cut. **Reason.** What
the assistant reads is what costs seconds. Audit tools are unchanged.

## D51 Confirmation emails (7 Dec 2026, v0.8.0)

**Decision.** Consent via `set_contact_email`; the outbox row is inserted in the booking's own
transaction; a worker sends via Brevo after commit; honest status; caps; no user text in
emails; `EMAIL_MODE=off|log|brevo`. **Reason.** Commit means queued, rollback means nothing;
an email can never claim more than happened.

## D52 plan_trip, destination_info, search_transfers (7 Dec 2026, v0.8.0)

**Decision.** One call plans flights, stays, activities and packages; transfers are
activities with category `transfer`, so every kind path (book, cancel, repair) works without a
new kind. **Reason.** Fewer assistant steps; no schema change.

## D53 Fixes from manual testing of 0.8.0 (7 Dec 2026)

1. **A stay's own room blocked its date change.** Searches for a trip
   (`search_stays(trip_id=...)`) and stay repairs count the trip's own held units as free.
   A plain booking of a held room is still refused.
2. **False "the trip changed" warning** after booking several items. The confirmation stores
   the last receipt seq; the warning appears only if a change, cancellation, reset or
   disruption happened since. Otherwise a neutral `trip_total_note`.
3. **Expired quotes.** Step 1 re-quotes the same rows at the current price, says whether the
   price changed and asks again; step 2 never books an expired quote.
4. **Price labels** say per person / per night / per car and total.

Regression tests: `tests/unit/test_v081_regressions.py`.

## D54 Inventory v2: variety and real places (7 Dec 2026)

**Decision.** New product codes `GH-` (stays) and `GX-` (activities, transfers), scopes
`S2:`/`A2:`. Hubs get 10+ properties (hotel to villa, six price styles); about 50 cities have
curated real landmarks and neighbourhoods (`attractions.py`); elsewhere names are honest
("central X", "near X airport") rather than invented districts. Transfers T1-T4: shuttle and
private car, both directions; cars priced per car, up to 3 per car. v1 `GS-`/`GA-` rows stay
in the database for old quotes and receipts but are no longer searched. **Reason.** Changing
v1 rows would break the rule that booked rows never change.

## D55 Whole-trip booking and cancellation, itinerary, coordinated repairs (7 Dec 2026, v0.9.0)

**Decision.**
- `book_trip`: step 1 makes one ordinary confirmation per quote and shows one combined
  preview; step 2 books them all through `booking.book` inside ONE transaction: all or
  nothing. Each item keeps its own receipt, so ledger and verification are exactly those of
  single bookings; retries return duplicates.
- `cancel_trip`: step 1 computes each refund by running the real cancellations, in order,
  inside a savepoint and rolling it back. This is needed because cancelling one booking can
  change the next one's refund (the 3-per-trip regret-window limit); a naive per-booking
  preview would show refunds step 2 can't honour. Step 2 re-previews each booking and aborts
  everything if any refund differs from what was shown.
- `get_itinerary`: day by day in local time, with gaps (nights without a stay).
- `find_repairs` adds a `recommended_plan`: the first option per step, the trip total after
  and whether the whole repair fits the budget.

**Reason.** One yes for a package is what a customer expects; atomicity keeps the receipts
honest. No new tables or kinds: the bundles are compositions of tested paths.

## D56 Indicative currencies and local deadlines (7 Dec 2026, v0.9.0)

**Decision.** US$/€/£ figures at fixed sample rates (7 Dec 2026: US$1 = ₹85, €1 = ₹92,
£1 = ₹108), display only, never stored in a receipt. Cancellation deadlines are shown in the
item's local time (flight origin, else city). **Reason.** Readability without touching the
ledger or hashes.

## D57 Resend, nearby recommendations, smaller plans (7 Dec 2026, v0.9.0)

**Decision.**
- `resend_confirmation`: a copy to the current consented address; at most 2 per receipt,
  2 minutes apart, never while one is queued or sending, inside every cap. It writes no
  receipt: an email is not a ledger event.
- `destination_info` ranks places worth adding by rough door-to-door time (road or rail at
  60 km/h up to 700 km; direct flights at 750 km/h plus 2.5 h) and labels them day trip /
  1-2 nights / 2+ nights; with `nights` it shows only what fits. Estimates, and labelled so.
- `plan_trip` brief rows keep only what the summary shows and drop the terms (shown at
  `book_trip` step 1): reply text 16.5 KB -> 11.3 KB.

**Trade-off recorded.** 26 tools make the tool list 35 KB (23 KB at D50). It buys fewer calls
per journey; the net effect per conversation is assistant-side and not measured here.

## D58 Ground transport: trains, buses and cabs (9 Dec 2026, v0.10.0)

**Decision.** Trains, buses and cabs are sample inventory generated on demand like flights
(D49): one scope per route-day (`GT:`, `GB:`, `GC:`) or city-day for local cabs (`GL:`), from
the seeded RNG and the cities' fixed records only, stored in `inventory` with the new kinds
`train`, `bus` and `cab` (migration 0004 widens the kind CHECKs; nothing else changes).
- Road and rail distance is 1.35 times the straight line (Pune to Agra ~1,400 km).
- Train: same country with passenger rail, up to 2,500 km; 2 to 4 departures a day. India:
  SL 0.45-0.55, 3AC 1.10-1.45, 2AC 1.60-2.00, 1AC 2.70-3.40 rupees per km per person, at
  54-70 km/h by train type (Pune to Agra about 23 h); elsewhere STD and FIRST. Fares are fixed
  per service, so `destination_info` can quote the same figures from memory.
- Bus: same country, up to 1,500 km, 40 km/h, 0.9-2.7 rupees per km, mostly evening.
- Cab: per car (sedan up to 4, SUV up to 6). Intercity: same country, 11-16 rupees per km,
  50 km/h. The brief says up to about 600 km but also expects a Pune-Agra (1,400 km) cab, so
  cabs go up to 1,500 km and over 600 km are a long drive with two drivers (allowance
  included). Local: a ride within the city, or a 4 h / 8 h rental.
- `compare_modes_route` reuses the searches (same quotes and terms) and adds door-to-door
  time: flights +2.5 h (as `destination_info`), trains +1 h, buses +45 min, cabs 0. Best
  balance is the lowest sum of price / cheapest + door-to-door / fastest. `compare_options`
  is unchanged (one kind).

- Booking: book_item, book_trip, preview_change, change_booking, cancel_booking, cancel_trip,
  the summary, ledger, receipts and split_costs need only labels: the title carries the train
  number and class, the bus type or the cab vehicle; cabs are counted in cars. The sample
  refund policy is the same (full 48+ hours before, 50% within 48 hours, none after).
- Trains and buses arrive like flights: a stay or activity in the arrival city depends on
  them, and they count as a way in when a flight is cancelled. Cabs are roots nothing hangs on.
- `break_my_trip` refuses trains, buses and cabs with a plain reason (no train-cancellation
  repair case yet); `compare_options` ranks them like flights (price, time, budget).

**Reason.** Copying the flight path keeps quotes, capacity, refunds and receipts identical,
with no new tables and no special cases beyond labels.
