"""D12: tools return plain-words results instead of raising."""

from receipts.errors import DomainError, safe_tool


def test_domain_error_becomes_plain_result():
    @safe_tool
    def tool():
        raise DomainError("That flight is sold out.", ["Try the 18:40 flight", "Try 12 Dec"])

    assert tool() == {
        "ok": False,
        "error": "That flight is sold out.",
        "alternatives": ["Try the 18:40 flight", "Try 12 Dec"],
    }


def test_unexpected_error_hides_stack_trace():
    @safe_tool
    def tool():
        raise RuntimeError("db exploded at line 42")

    out = tool()
    assert out["ok"] is False
    assert "line 42" not in out["error"]
    assert len(out["alternatives"]) == 2


async def test_async_tools_are_wrapped_too():
    @safe_tool
    async def tool():
        raise DomainError("Quote expired.")

    assert (await tool())["error"] == "Quote expired."


def test_wrapper_keeps_signature_for_schema():
    import inspect

    @safe_tool
    def tool(trip_id: str, budget_rupees: int = 0) -> dict:
        return {}

    assert list(inspect.signature(tool).parameters) == ["trip_id", "budget_rupees"]
