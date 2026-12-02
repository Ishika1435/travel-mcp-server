"""Audit batch 2 against the deployed server: B8, C17 and create_trip's full trip_id.
(B12 boundaries and B13 locking need a controlled clock and database; they are unit tests.)"""

from __future__ import annotations

from mcp import Client


async def call(client: Client, tool: str, args: dict) -> dict:
    out = (await client.call_tool(tool, args)).structured_content
    assert out is not None
    return out


async def test_typo_gets_did_you_mean(mcp_url):
    async with Client(mcp_url) as client:
        out = await call(client, "search_activities", {"city": "Mumbaai", "date": "2027-03-16"})
        assert out["ok"] is False and "Did you mean Mumbai?" in out["error"], out
        dilli = await call(client, "search_activities", {"city": "Dilli", "date": "2027-03-16"})
        assert dilli["ok"] and dilli["query"]["city"].startswith("Delhi")


async def test_annotations_and_wording(mcp_url):
    async with Client(mcp_url) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
        assert tools["change_booking"].annotations.destructive_hint is True
        out = await call(client, "verify_receipt", {"receipt_id": "rc_doesnotexist"})
        assert out["ok"] is False and "every write" in out["error"]


async def test_create_trip_shows_the_full_trip_id_once(mcp_url):
    async with Client(mcp_url) as client:
        out = await call(client, "create_trip", {"budget_rupees": 5000,
                                                 "label": "audit batch 2 (throwaway)"})
        assert out["trip_id"] in out["next_step"] and "any chat" in out["next_step"]
        assert out["trip_id"] not in out["receipt_text"]
        await call(client, "reset_demo_data", {"trip_id": out["trip_id"]})
