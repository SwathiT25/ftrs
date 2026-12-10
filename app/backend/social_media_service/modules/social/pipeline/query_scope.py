"""Per-query date-range scope, propagated deterministically into retrieval.

WHY A CONTEXTVAR, NOT A TOOL-CALL ARGUMENT
-------------------------------------------
`get_volume_trend` already takes `start_date`/`end_date` as LLM-supplied arguments,
and that's fine there - a missed date on an occasional analytics call just widens
that one count. But a query-level date scope needs to apply to EVERY search tool
call for the whole query, and Scout can make several search calls in one turn
(up to `MAX_TOOL_CALLS_PER_TURN`, dispatched concurrently) - relying on the model
to correctly copy the same two dates onto every single call is exactly the kind of
LLM-compliance dependency this codebase avoids elsewhere for anything that needs to
be reliable (see scout.py's deterministic cosine scope filter, or the citation-ID
scrub backstop). A contextvar set ONCE per query and read by the deterministic SQL-
building code can't be "forgotten" on some tool calls and not others.

WHY NOT A PLAIN MODULE GLOBAL
------------------------------
`api.py` can serve concurrent HTTP requests from different users in different
threads. A plain mutable global would race: one request's date range could leak
into another's concurrently-running query. `contextvars.ContextVar` is the correct
primitive - naturally isolated per logical call chain, and (like OpenTelemetry's own
context, which is built the same way) explicitly propagable across thread pool
boundaries when needed.

PROPAGATION ACROSS THREADS
---------------------------
Set once per query in `agents/scout.py::run_scout`, in the main request thread, from
the `start_date`/`end_date` on Scout's `begin` call. Read by `keyword_search.py`,
`retrieval/evidence.py` and `tools/author_tools.py`.

`contextvars.ContextVar`s are NOT automatically inherited by `ThreadPoolExecutor`
workers, and there are TWO nested pool boundaries between the setter and those
readers. Both must propagate the scope or it silently reverts to its `None` default
and filters nothing:

  1. `agents/tool_dispatch.py::dispatch_tool_calls` - dispatches the turn's search
     tool calls off the request thread. Propagates by running each call inside a
     `contextvars.copy_context()` taken in the calling thread (read that function's
     comment before changing it; the shared-Context shortcut raises under load).
  2. `pipeline.py`'s cross-platform fan-out - `snapshot()` / `apply()` around the
     per-platform branches, the same pattern used there for OTel span context.

Boundary 1 was missing for one release cycle: the pattern originally lived in the
deleted `retrieval_agent.py::_run_parallel` and its replacement did not inherit it,
which left every date filter in retrieval inert while `sql_filter` itself kept
testing green (its tests never crossed a thread). See
`tests/test_tool_dispatch_context.py`.
"""
import contextvars
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from social_media_service.modules.social.domain.platforms import PlatformSpec

_start_date: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "query_scope_start_date", default=None
)
_end_date: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "query_scope_end_date", default=None
)


def set_date_range(start_date: str | None, end_date: str | None) -> None:
    _start_date.set(start_date)
    _end_date.set(end_date)


def get_date_range() -> tuple[str | None, str | None]:
    return _start_date.get(), _end_date.get()


def snapshot() -> tuple[str | None, str | None]:
    """Alias for `get_date_range()`, named for call sites that just want to capture
    the current values to re-apply in a worker thread (see e.g. retrieval_agent.py).
    """
    return get_date_range()


def apply(start_date: str | None, end_date: str | None) -> None:
    """Alias for `set_date_range()`, named for call sites re-applying a captured
    snapshot inside a worker thread.
    """
    set_date_range(start_date, end_date)


def sql_filter(spec: "PlatformSpec") -> tuple[str, list]:
    """Returns (extra_sql, extra_params) applying the active date scope to a query
    against `spec`'s table, or ("", []) if no scope is set OR this platform's
    timestamp can't be trusted for a hard filter.

    Shared by keyword_search.py and retrieval/evidence.py so there is exactly one
    place that decides how the scope becomes SQL, rather than two copies that could
    drift - both need the identical exception below.

    Two classes of platform are deliberately excluded from filtering rather than
    just left unfiltered by omission:

    * `timestamp_is_estimated` - the stored date measures the wrong moment (a scrape
      time, say). Hard-excluding rows by an unreliable date would silently and
      wrongly drop genuinely in-window content. Better to let it through and rely on
      the `ts=SCRAPE-TIME-NOT-POST-TIME` flag to keep the Analyst honest about it.
    * `timestamp_missing` - the column exists but is unpopulated (pinterest: 0 of 593
      rows). `col >= X` is never true of NULL, so filtering would silently remove the
      platform from every date-scoped query instead of bounding it.
    """
    start_date, end_date = get_date_range()
    if not start_date and not end_date:
        return "", []
    if spec.timestamp_is_estimated or spec.timestamp_missing:
        return "", []
    parts, params = [], []
    if start_date:
        parts.append(f"{spec.timestamp_col} >= %s")
        params.append(start_date)
    if end_date:
        parts.append(f"{spec.timestamp_col} < %s::date + interval '1 day'")
        params.append(end_date)
    return " AND " + " AND ".join(parts), params
