"""Live progress for one ADS-B chat request: which agents and evidence tools are running.

The endpoint sets ``SINK`` to a callable before starting the request task; agents and tools call
``emit``. Events carry only role/tool names, short argument hints and timings -- no evidence
rows or model text -- and a missing or failing sink is silently ignored: progress is a
display aid and must never change or fail an answer.
"""
from __future__ import annotations

import contextvars
import time
from typing import Any, Callable

SINK: contextvars.ContextVar[Callable[[dict[str, Any]], None] | None] = contextvars.ContextVar(
    "adsb_chat_progress_sink", default=None,
)

# Argument names worth showing next to a tool call ("hex 800c42", "window 2026-10-01..").
_HINT_KEYS = ("hex", "hex_code", "identifier", "aircraft", "callsign", "registration", "country",
              "category", "metric",
              "start", "end", "date", "day", "hours", "window", "limit", "airport", "query")


def emit(kind: str, **fields: Any) -> None:
    sink = SINK.get()
    if sink is None:
        return
    try:
        sink({"kind": kind, "t": round(time.time(), 3), **fields})
    except Exception:  # never let the display channel break a request
        pass


def argument_hints(arguments: Any, limit: int = 3) -> list[str]:
    """A few short 'name value' hints from a tool call's arguments."""
    if not isinstance(arguments, dict):
        return []
    hints = []
    for key in _HINT_KEYS:
        value = arguments.get(key)
        if value in (None, "", [], {}):
            continue
        text = str(value)
        hints.append(f"{key} {text[:40]}{'…' if len(text) > 40 else ''}")
        if len(hints) >= limit:
            break
    return hints
