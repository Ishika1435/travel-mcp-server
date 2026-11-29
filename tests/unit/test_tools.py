"""D2: every tool and argument is described for an assistant that has never seen our code."""

from __future__ import annotations

from mcp import Client

from receipts.server import mcp

EXPECTED = {"ping", "search_flights", "search_stays", "search_activities"}


async def test_tools_listed_with_descriptions():
    async with Client(mcp) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert EXPECTED <= set(tools)
    for name in EXPECTED - {"ping"}:
        t = tools[name]
        assert len(t.description) > 200, name
        assert "quote_id" in t.description and "ok: false" in t.description
        for arg, schema in t.input_schema["properties"].items():
            assert schema.get("description"), f"{name}.{arg} has no description"
        assert t.annotations.read_only_hint is True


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
