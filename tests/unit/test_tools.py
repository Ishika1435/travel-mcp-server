"""D2: every tool and argument is described for an assistant that has never seen our code."""

from __future__ import annotations

from mcp import Client

from receipts.server import mcp

EXPECTED = {"ping", "search_flights", "search_stays", "search_activities", "create_trip",
            "book_item", "get_trip_summary", "get_ledger", "verify_receipt"}


async def test_tools_listed_with_descriptions():
    async with Client(mcp) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert EXPECTED <= set(tools)
    for name in EXPECTED - {"ping"}:
        t = tools[name]
        assert len(t.description) > 200, name
        for arg, schema in t.input_schema["properties"].items():
            assert schema.get("description"), f"{name}.{arg} has no description"
    for name in ("search_flights", "search_stays", "search_activities"):
        assert "quote_id" in tools[name].description and "ok: false" in tools[name].description
    for name in ("search_flights", "search_stays", "search_activities", "get_trip_summary",
                 "get_ledger", "verify_receipt"):
        assert tools[name].annotations.read_only_hint is True, name
    for name in ("create_trip", "book_item"):
        assert tools[name].annotations.read_only_hint is False, name
    assert "book_item" in tools["create_trip"].description
    assert "duplicate" in tools["book_item"].description


async def test_ledger_resource_template_is_listed():
    async with Client(mcp) as client:
        templates = (await client.list_resource_templates()).resource_templates
    assert any(t.uri_template == "trip://{trip_id}/ledger" for t in templates)


async def test_ping_in_process():
    async with Client(mcp) as client:
        result = await client.call_tool("ping", {})
    assert result.structured_content["ok"] is True


def test_warm_up_runs_searches_and_keeps_nothing(seeded):
    """The startup warm-up exercises all three searches inside a rolled-back transaction."""
    from sqlalchemy import func, select
    from sqlalchemy.orm import Session

    from receipts.models import Quote
    from receipts.server import warm_up

    with Session(seeded) as s:
        before = s.scalar(select(func.count()).select_from(Quote))
    assert warm_up() is True
    with Session(seeded) as s:
        assert s.scalar(select(func.count()).select_from(Quote)) == before


async def test_book_item_description_sets_the_two_step_confirmation():
    """D23 and D40: book only after the user's yes to the details and terms; pass on the receipt."""
    async with Client(mcp) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    d = tools["book_item"].description
    assert "in two steps" in d and "It books nothing" in d
    assert "awaiting_confirmation" in d and "confirmation_id" in d
    assert "Never call step 2 without the user's yes" in d
    assert "differs from what they asked" in d
    assert "free_cancellation_until" in d and "regret window" in d
    assert "Several confirmations can be open at once" in d
    assert "one item at a time" not in d and "out of date" not in d
    assert "receipt_id and its receipt number" in d and "verify_receipt" in d
    assert "confirmation_id" in tools["book_item"].input_schema["properties"]
    for name in ("search_flights", "search_stays", "search_activities"):
        s = tools[name].description
        assert "free_cancellation_until" in s and "refund_if_cancelled_now" in s, name
        assert "after the user says yes" in s, name


async def test_reset_wording_rules_out_a_system_wide_reset():
    """D29: a live Claude test offered a 'system-wide demo reset'; no such thing exists."""
    from receipts.server import INSTRUCTIONS

    async with Client(mcp) as client:
        d = {t.name: t for t in (await client.list_tools()).tools}["reset_demo_data"].description
    assert d.startswith("Reset exactly one trip, given by trip_id")
    assert "There is no way to reset all trips from here" in d
    assert ("If the user asks to reset everything, reset only the current trip and tell them "
            "that only this trip was reset") in d
    assert "never offer a system-wide reset" in INSTRUCTIONS
