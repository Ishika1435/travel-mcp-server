# Performance (D48)

Every number here was measured by `scripts/bench.py`; nothing is estimated unless it says so.

## What the measurements say about the 30–40 s demo replies

- **The warm server is not the cause.** On the live Render service (warm), searches took
  10–15 ms of server time and about 100 ms round trip from India.
- **Cold starts were not measured** (the instance was awake both times). Render documents that a
  free service sleeps after 15 idle minutes and takes tens of seconds to wake; the keep-alive
  workflow (`.github/workflows/keepalive.yml`) now pings `/health` every 10 minutes.
- **What the assistant reads was large.** Every turn carried 28.6 KB of tool schemas, and each
  reply was sent twice (structured and as indented JSON text). Booking replies were 3–4 KB of
  text that the tool descriptions told the assistant to show in full. Reading and rewriting
  that is model time, outside this server; it is reduced below but can only be measured from
  the assistant side (see "Assistant-side time").

## Live service, v0.7.1 (before), /health and searches only

- Measured 2026-12-07 13:25 UTC against `https://receipts-mcp.onrender.com/mcp`, server version 0.7.1, flow `search`, 5 round(s).
- Tools listed: 18. Server instructions: 1,703 chars. Tool descriptions: 15,653 chars. Whole tools/list: 28,583 bytes (sent to the assistant's context every turn).
- First /health: 258 ms (HTTP 200, {"status":"ok","version":"0.7.1"}). A cold Render instance shows here as tens of seconds.

| Call | n | round trip p50 | round trip p95 | server_ms p50 | server_ms p95 | HTTP body p50 | reply text p50 |
|---|---|---|---|---|---|---|---|
| `/health (warm)` | 3 | 106 ms | 106 ms | not reported | not reported | 0 B | 0 B |
| `initialize` | 1 | 106 ms | 106 ms | not reported | not reported | 2,033 B | 0 B |
| `tools/list` | 1 | 95 ms | 95 ms | not reported | not reported | 28,624 B | 0 B |
| `search_flights` | 5 | 102 ms | 264 ms | 10 ms | 128 ms | 7,264 B | 3,715 B |
| `search_stays` | 5 | 110 ms | 256 ms | 15 ms | 24 ms | 9,997 B | 5,247 B |
| `search_activities` | 5 | 106 ms | 118 ms | 11 ms | 13 ms | 7,147 B | 3,648 B |


## Local, same machine and database: before and after brief replies

### Local, before (main, v0.7.1)

- Measured 2026-12-07 13:45 UTC against `http://127.0.0.1:8001/mcp`, server version 0.7.1, flow `full`, 5 round(s).
- Tools listed: 18. Server instructions: 1,703 chars. Tool descriptions: 15,653 chars. Whole tools/list: 28,583 bytes (sent to the assistant's context every turn).
- First /health: 11 ms (HTTP 200, {"status":"ok","version":"0.7.1"}). A cold Render instance shows here as tens of seconds.

| Call | n | round trip p50 | round trip p95 | server_ms p50 | server_ms p95 | HTTP body p50 | reply text p50 |
|---|---|---|---|---|---|---|---|
| `/health (warm)` | 3 | 2 ms | 2 ms | not reported | not reported | 0 B | 0 B |
| `initialize` | 1 | 10 ms | 10 ms | not reported | not reported | 2,033 B | 0 B |
| `tools/list` | 1 | 7 ms | 7 ms | not reported | not reported | 28,624 B | 0 B |
| `create_trip` | 5 | 37 ms | 436 ms | not reported | not reported | 3,111 B | 1,491 B |
| `search_flights` | 5 | 20 ms | 32 ms | 14 ms | 24 ms | 7,265 B | 3,715 B |
| `book_item` | 10 | 66 ms | 152 ms | not reported | not reported | 6,944 B | 3,423 B |
| `get_trip_summary` | 5 | 45 ms | 113 ms | not reported | not reported | 3,744 B | 1,862 B |
| `get_receipt` | 5 | 34 ms | 49 ms | not reported | not reported | 3,517 B | 1,686 B |
| `verify_receipt` | 5 | 17 ms | 23 ms | not reported | not reported | 2,263 B | 1,113 B |
| `break_my_trip` | 5 | 74 ms | 96 ms | not reported | not reported | 6,104 B | 2,990 B |
| `find_repairs` | 5 | 44 ms | 102 ms | 37 ms | 82 ms | 7,663 B | 3,978 B |
| `preview_change` | 5 | 34 ms | 78 ms | not reported | not reported | 3,543 B | 1,714 B |
| `cancel_booking` | 5 | 90 ms | 94 ms | not reported | not reported | 7,783 B | 3,829 B |
| `reset_demo_data` | 5 | 48 ms | 70 ms | not reported | not reported | 5,527 B | 2,709 B |

### Local, after (mentor-feedback, brief replies)

- Measured 2026-12-07 13:45 UTC against `http://127.0.0.1:8000/mcp`, server version 0.7.1, flow `full`, 5 round(s).
- Tools listed: 18. Server instructions: 1,382 chars. Tool descriptions: 8,242 chars. Whole tools/list: 23,081 bytes (sent to the assistant's context every turn).
- First /health: 9 ms (HTTP 200, {"status":"ok","version":"0.7.1"}). A cold Render instance shows here as tens of seconds.

| Call | n | round trip p50 | round trip p95 | server_ms p50 | server_ms p95 | HTTP body p50 | reply text p50 |
|---|---|---|---|---|---|---|---|
| `/health (warm)` | 3 | 2 ms | 2 ms | not reported | not reported | 0 B | 0 B |
| `initialize` | 1 | 5 ms | 5 ms | not reported | not reported | 1,708 B | 0 B |
| `tools/list` | 1 | 5 ms | 5 ms | not reported | not reported | 23,125 B | 0 B |
| `create_trip` | 5 | 28 ms | 37 ms | 23 ms | 31 ms | 1,709 B | 776 B |
| `search_flights` | 5 | 17 ms | 18 ms | 11 ms | 13 ms | 5,768 B | 2,686 B |
| `book_item` | 10 | 36 ms | 119 ms | 29 ms | 114 ms | 2,737 B | 1,270 B |
| `get_trip_summary` | 5 | 31 ms | 45 ms | 25 ms | 38 ms | 2,387 B | 1,086 B |
| `get_receipt` | 5 | 33 ms | 53 ms | 27 ms | 44 ms | 3,517 B | 1,676 B |
| `verify_receipt` | 5 | 16 ms | 45 ms | 11 ms | 32 ms | 2,073 B | 940 B |
| `break_my_trip` | 5 | 63 ms | 169 ms | 56 ms | 156 ms | 2,235 B | 1,020 B |
| `find_repairs` | 5 | 35 ms | 51 ms | 30 ms | 43 ms | 6,451 B | 3,048 B |
| `preview_change` | 5 | 29 ms | 41 ms | 23 ms | 32 ms | 2,640 B | 1,228 B |
| `cancel_booking` | 5 | 71 ms | 90 ms | 65 ms | 85 ms | 3,200 B | 1,501 B |
| `reset_demo_data` | 5 | 43 ms | 47 ms | 38 ms | 43 ms | 3,130 B | 1,472 B |


## v0.9.0: whole-trip tools (D55-D57)

Measured on a disposable local Postgres (port 5433) with the scratch server on port 8001; the
full flow now also runs plan_trip -> book_trip (2 steps) -> get_itinerary -> cancel_trip
(2 steps) on a throwaway trip. Same machine as the tables above; the absolute numbers are
lower than the 13:45 run because the database here is small and fresh, so compare sizes
across runs, not milliseconds.

### Local, v0.9.0 (whole-trip tools), full flow plus a whole-trip round

- Measured 2026-12-07 17:38 UTC against `http://localhost:8001/mcp`, server version 0.9.0 (code as measured; /health still said 0.8.0 before the version bump), flow `full`, 5 round(s).
- Tools listed: 26. Server instructions: 1,907 chars. Tool descriptions: 12,053 chars. Whole tools/list: 35,033 bytes (sent to the assistant's context every turn).
- First /health: 2053 ms (HTTP 200, {"status":"ok","version":"0.8.0"}). A cold Render instance shows here as tens of seconds.

| Call | n | round trip p50 | round trip p95 | server_ms p50 | server_ms p95 | HTTP body p50 | reply text p50 |
|---|---|---|---|---|---|---|---|
| `/health (warm)` | 3 | 1 ms | 1 ms | not reported | not reported | 0 B | 0 B |
| `initialize` | 1 | 4 ms | 4 ms | not reported | not reported | 2,241 B | 0 B |
| `tools/list` | 1 | 3 ms | 3 ms | not reported | not reported | 35,077 B | 0 B |
| `create_trip` | 10 | 11 ms | 18 ms | 8 ms | 14 ms | 1,707 B | 775 B |
| `search_flights` | 5 | 6 ms | 8 ms | 3 ms | 5 ms | 6,960 B | 3,265 B |
| `book_item` | 10 | 14 ms | 34 ms | 11 ms | 31 ms | 3,028 B | 1,414 B |
| `get_trip_summary` | 5 | 15 ms | 17 ms | 13 ms | 14 ms | 2,581 B | 1,180 B |
| `get_receipt` | 5 | 12 ms | 13 ms | 9 ms | 11 ms | 3,515 B | 1,675 B |
| `verify_receipt` | 5 | 6 ms | 7 ms | 4 ms | 4 ms | 2,071 B | 939 B |
| `break_my_trip` | 5 | 24 ms | 26 ms | 20 ms | 23 ms | 2,235 B | 1,020 B |
| `find_repairs` | 5 | 15 ms | 15 ms | 12 ms | 13 ms | 7,945 B | 3,773 B |
| `preview_change` | 5 | 10 ms | 11 ms | 8 ms | 8 ms | 2,638 B | 1,227 B |
| `cancel_booking` | 5 | 27 ms | 29 ms | 24 ms | 25 ms | 3,773 B | 1,782 B |
| `plan_trip` | 5 | 27 ms | 28 ms | 24 ms | 25 ms | 23,726 B | 11,301 B |
| `book_trip` | 10 | 33 ms | 86 ms | 30 ms | 83 ms | 3,834 B | 1,806 B |
| `get_itinerary` | 5 | 5 ms | 5 ms | 2 ms | 3 ms | 3,133 B | 1,436 B |
| `cancel_trip` | 10 | 88 ms | 98 ms | 85 ms | 95 ms | 2,729 B | 1,261 B |
| `reset_demo_data` | 10 | 19 ms | 21 ms | 17 ms | 18 ms | 3,130 B | 1,472 B |

What changed and what it means:

- **Fewer calls per journey.** Booking a package was 2 calls per item (6-10 for a trip with
  transfers); `book_trip` is 2 calls for all of it. Cancelling a trip was 2 calls per booking;
  `cancel_trip` is 2. Each call saved is one assistant step, which is where the seconds are.
- **plan_trip reply text:** 16,460 B before trimming the brief rows, 11,301 B after (-31%),
  measured in two runs of this same flow. `detail='full'` still returns every option.
- **Server time stays small:** every tool's p95 is under 100 ms here. `cancel_trip` step 1 is
  the slowest (85-95 ms) because it runs the real cancellations in a savepoint to get exact
  refunds, then rolls them back.
- **Cost:** 8 more tools since v0.7.1 make the tool list 35 KB (was 23 KB after D50, 28.6 KB
  before it). That is read by the assistant once per turn. It buys fewer turns; whether the
  trade is a net win per conversation is an assistant-side observation, not measured here.
- None of this is customer-facing latency. A chat turn = assistant reading + writing + these
  round trips; only the last part is in this file.


## Assistant-side time

`server_ms` (in every reply) and the round trip above are the server's share. The rest of a
chat turn is the assistant reading the tool list and replies and writing its answer. That is
recorded during a rehearsal chat as an observation, not as a benchmark.
