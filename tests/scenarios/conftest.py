import os

import pytest

# D50: tools reply briefly by default. These scenarios check the audit guarantees, so they
# ask for every field with detail="full"; tests marked `brief` see the default replies.
DETAIL_TOOLS = {
    "search_flights", "search_stays", "search_activities", "create_trip", "book_item",
    "preview_change", "change_booking", "cancel_booking", "reset_demo_data", "break_my_trip",
    "find_repairs", "get_trip_summary",
}


def pytest_addoption(parser):
    parser.addoption("--url", default=os.environ.get("MCP_URL", "http://localhost:8000/mcp"))


def pytest_configure(config):
    config.addinivalue_line("markers", "brief: see the default (brief) replies, not detail='full'")


@pytest.fixture
def mcp_url(request) -> str:
    return request.config.getoption("--url")


@pytest.fixture(autouse=True)
def _full_detail(request, monkeypatch):
    if request.node.get_closest_marker("brief"):
        return
    from mcp import Client

    original = Client.call_tool

    async def call_tool(self, name, arguments=None, *args, **kwargs):
        if name in DETAIL_TOOLS and arguments is not None and "detail" not in arguments:
            arguments = {**arguments, "detail": "full"}
        return await original(self, name, arguments, *args, **kwargs)

    monkeypatch.setattr(Client, "call_tool", call_tool)
