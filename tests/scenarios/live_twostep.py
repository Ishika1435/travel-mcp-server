"""book_item is two steps (D40). Scenarios that only need something booked use book_confirmed:
step 1 returns the details, terms and a confirmation_id; step 2 books with it."""

from __future__ import annotations

from mcp import Client


async def book_confirmed(client: Client, args: dict) -> dict:
    first = (await client.call_tool("book_item", args)).structured_content
    assert first is not None
    if not first.get("ok") or first.get("status") != "awaiting_confirmation":
        return first  # an error, or a quote this trip already holds (duplicate)
    assert first["needs_confirmation"] is True and first["booked"] is False, first
    assert first["confirmation_id"].startswith("cf_"), first
    assert {"free_cancellation_until", "refund_if_cancelled_now"} <= set(first["cancellation"])
    out = (await client.call_tool(
        "book_item", {**args, "confirmation_id": first["confirmation_id"]})).structured_content
    assert out is not None
    return out
