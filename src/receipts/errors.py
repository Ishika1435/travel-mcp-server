"""Plain-words errors (D12).

Tools never raise to the client. Domain problems become
{"ok": False, "error": "...", "alternatives": [...]}; anything unexpected is logged
and turned into a plain message without a stack trace.
"""

from __future__ import annotations

import functools
import inspect
import logging
from typing import Any, Callable

log = logging.getLogger("receipts")


class DomainError(Exception):
    """A problem the caller can understand and act on."""

    def __init__(self, message: str, alternatives: list[str] | None = None):
        super().__init__(message)
        self.message = message
        self.alternatives = alternatives or []


def error_result(message: str, alternatives: list[str] | None = None) -> dict[str, Any]:
    return {"ok": False, "error": message, "alternatives": alternatives or []}


_WANT = {"number": "a number", "integer": "a whole number", "string": "text",
         "boolean": "true or false", "object": "an object", "array": "a list"}


def _want(schema: dict[str, Any]) -> str:
    kinds = [s.get("type") for s in schema.get("anyOf", [schema]) if s.get("type") != "null"]
    optional = any(s.get("type") == "null" for s in schema.get("anyOf", []))
    text = " or ".join(_WANT.get(k, str(k)) for k in kinds if k) or "a valid value"
    return text + (", or left out" if optional else "")


def plain_validation_error(tool_name: str, schema: dict[str, Any],
                           errors: list[dict[str, Any]]) -> dict[str, Any]:
    """B7: the SDK rejects wrong types and missing arguments before our code runs. Say what
    was wrong in plain words, in the same ok: false shape as every other error."""
    props = schema.get("properties", {})
    parts = []
    for e in errors:
        loc = e.get("loc") or ()
        arg = str(loc[0]) if loc else "the arguments"
        prop = props.get(arg, {})
        if e.get("type") == "missing":
            part = f"{arg} is missing"
        else:
            shown = repr(e.get("input"))
            shown = "nothing (null)" if e.get("input") is None else (
                shown if len(shown) <= 40 else shown[:37] + "...")
            part = f"{arg} must be {_want(prop)}, but got {shown}"
        if prop.get("description"):
            part += f" ({prop['description'].rstrip('.')})"
        parts.append(part)
    return error_result(
        f"{tool_name} didn't run: " + "; ".join(dict.fromkeys(parts)) + ". Nothing was changed.",
        [f"Call {tool_name} again with these arguments fixed",
         "If a detail is missing, ask the user for it rather than guessing"],
    )


# B13: if the database dropped mid-commit, the server can't know whether a write was saved,
# so it doesn't claim "nothing was changed". Every write is safe to repeat with the same id.
UNEXPECTED = ("Something went wrong on our side while doing that. If it was a booking, change, "
              "cancellation or reset, it may or may not have been saved.")
UNEXPECTED_NEXT = [
    "Call get_trip_summary to see the trip as it is now before trying again",
    "Repeating book_item with the same confirmation_id, or change_booking or cancel_booking "
    "with the same preview_id, is safe: it never charges or refunds twice",
]


def safe_tool(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap a tool so it always returns a result instead of raising, and measure it (D48):
    every dict reply gets server_ms for the whole call, and one log line records the time,
    SQL statement count and reply size."""
    from receipts import metrics

    if inspect.iscoroutinefunction(fn):

        @functools.wraps(fn)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            m = metrics.Measure()
            token = metrics.current.set(m)
            try:
                out = await fn(*args, **kwargs)
            except DomainError as e:
                out = error_result(e.message, e.alternatives)
            except Exception:
                log.exception("unexpected error in tool %s", fn.__name__)
                out = error_result(UNEXPECTED, UNEXPECTED_NEXT)
            finally:
                metrics.current.reset(token)
            metrics.record(fn.__name__, m, out)
            return out

        return async_wrapper

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        m = metrics.Measure()
        token = metrics.current.set(m)
        try:
            out = fn(*args, **kwargs)
        except DomainError as e:
            out = error_result(e.message, e.alternatives)
        except Exception:
            log.exception("unexpected error in tool %s", fn.__name__)
            out = error_result(UNEXPECTED, UNEXPECTED_NEXT)
        finally:
            metrics.current.reset(token)
        metrics.record(fn.__name__, m, out)
        return out

    return wrapper
