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


def safe_tool(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap a tool so it always returns a result instead of raising."""

    if inspect.iscoroutinefunction(fn):

        @functools.wraps(fn)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            try:
                return await fn(*args, **kwargs)
            except DomainError as e:
                return error_result(e.message, e.alternatives)
            except Exception:
                log.exception("unexpected error in tool %s", fn.__name__)
                return error_result(
                    "Something went wrong on our side while doing that. Nothing was changed.",
                    ["Try the same call again", "Call get_trip_summary to see the current state"],
                )

        return async_wrapper

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except DomainError as e:
            return error_result(e.message, e.alternatives)
        except Exception:
            log.exception("unexpected error in tool %s", fn.__name__)
            return error_result(
                "Something went wrong on our side while doing that. Nothing was changed.",
                ["Try the same call again", "Call get_trip_summary to see the current state"],
            )

    return wrapper
