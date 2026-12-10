"""Bounded execution of a guarded query on the restricted reader pool (plan §8 "Plan checks and execution").

Per turn: <= 2 data SELECTs and <= 2 EXPLAINs (``TurnBudget``). Every execution is one REPEATABLE READ READ ONLY
transaction with ``SET LOCAL statement_timeout``; a plain ``EXPLAIN (FORMAT JSON)`` runs first and the query is
rejected when the plan is broader than the caps below; rows stream through a server-side cursor (prefetch 50)
and stop at the row/byte/cell caps.

EXPLAIN caps (calibrated 2026-10-06 against the live ``adsb_chat`` views; est. cost is unitless, rows are node
estimates, wall times are measured, 4 s timeout, shared host so +-2x noise):
  history 1h count            cost      875  est rows    30,852   0.08 s
  history 6h by category      cost   52,180  est rows ~1.1M       0.91-0.98 s
  history 12h by category     cost  136,937  est rows ~2.1M       2.08 s
  history 24h count(*)        cost   59,781                       3.6 s  (borderline)
  history 24h distinct / by category   cost 338k-568k, est rows 0.37-2.1M   >4 s (timeout)
  history 7d (any shape)      cost 1.3M-4.4M, est rows 18.2M (Seq Scan)     >4 s
  prediction (any window, no hex)  est rows 1, cost 100,938 - estimates are junk (53M rows, index on (hex,time) only)
  anomaly 90d / border 30d / live / airport joins  cost <= 1,600           <0.1 s
=> fast tier MAX_TOTAL_COST 150,000 and MAX_NODE_ROWS 3,000,000: admits <=12h history aggregates and all small
views within the 4 s statement timeout. Override with ADSB_NL2SQL_MAX_COST / ADSB_NL2SQL_MAX_ROWS /
ADSB_NL2SQL_STMT_TIMEOUT_S after re-calibrating.

Long tier (2026-10-06, Keshav: no time-window refusals). A plan over the fast caps but within the long caps, or a
fast-tier query that hits its statement timeout, raises ``LongRunNeeded`` instead of being refused; the caller
streams a notice and runs ``execute_long``: the same guarded SQL, re-EXPLAINed against the long caps, in its own
read-only transaction with a 600 s statement timeout, one long query at a time per process. Measured: September
military COUNT(DISTINCT hex) cost 1.5M, 2.5M rows, 69-299 s (I/O-bound heap reads; a SELECT DISTINCT subquery is no faster). Override with ADSB_NL2SQL_LONG_MAX_COST /
ADSB_NL2SQL_LONG_MAX_ROWS / ADSB_NL2SQL_LONG_TIMEOUT_S.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from .guard import GuardResult

log = logging.getLogger("adsb.chat_harness.nl2sql.executor")

MAX_ROWS = 200
MAX_BYTES = 256 * 1024
MAX_CELL_BYTES = 2048
PREFETCH = 50
ACQUIRE_TIMEOUT_S = 2.0
EXPLAIN_TIMEOUT_S = 1.5
MAX_SELECTS = 2
MAX_EXPLAINS = 2


def _env_num(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except ValueError:
        return default


def max_cost() -> float:
    return _env_num("ADSB_NL2SQL_MAX_COST", 150_000)


def max_node_rows() -> float:
    return _env_num("ADSB_NL2SQL_MAX_ROWS", 3_000_000)


def stmt_timeout_s() -> int:
    return max(1, min(5, int(_env_num("ADSB_NL2SQL_STMT_TIMEOUT_S", 4))))


def long_max_cost() -> float:
    return _env_num("ADSB_NL2SQL_LONG_MAX_COST", 25_000_000)


def long_max_rows() -> float:
    return _env_num("ADSB_NL2SQL_LONG_MAX_ROWS", 150_000_000)


def long_timeout_s() -> int:
    return max(30, min(900, int(_env_num("ADSB_NL2SQL_LONG_TIMEOUT_S", 600))))


def long_work_mem_mb() -> int:
    # The role keeps work_mem 8MB and temp_file_limit 128MB (superuser-only, so it cannot be raised here); a
    # larger per-transaction work_mem keeps the long tier's sorts/hashes in memory instead of spilling into it.
    return max(8, min(512, int(_env_num("ADSB_NL2SQL_LONG_WORK_MEM_MB", 128))))


LONG_QUEUE_WAIT_S = 120.0
_long_sem: Optional[asyncio.Semaphore] = None


class ExecError(Exception):
    def __init__(self, code: str, repairable: bool = False):
        super().__init__(code)
        self.code = code
        self.repairable = repairable


class LongRunNeeded(ExecError):
    """Over the fast tier but within the long tier: run it with ``execute_long`` instead of refusing."""

    def __init__(self, est_cost: float, est_rows: float):
        super().__init__("needs_long_run")
        self.est_cost = est_cost
        self.est_rows = est_rows


@dataclass
class TurnBudget:
    selects: int = 0
    explains: int = 0


@dataclass
class ExecResult:
    columns: list
    rows: list
    truncated: bool
    truncated_reason: str = ""
    est_cost: float = 0.0
    est_rows: float = 0.0
    ms: int = 0


def _walk(plan: dict, acc: list) -> None:
    acc.append(plan)
    for c in plan.get("Plans") or []:
        _walk(c, acc)


def check_plan(explain_json: Any, *, long: bool = False) -> tuple:
    """Return (total_cost, max_node_rows). Over the long caps: ExecError('plan_too_broad'). Over the fast caps
    only (and ``long`` is False): LongRunNeeded."""
    data = json.loads(explain_json) if isinstance(explain_json, (str, bytes)) else explain_json
    root = data[0]["Plan"]
    nodes: list = []
    _walk(root, nodes)
    cost = float(root.get("Total Cost", 0))
    rows = max(float(n.get("Plan Rows", 0)) for n in nodes)
    if cost > long_max_cost() or rows > long_max_rows():
        log.info("nl2sql plan_too_broad est_cost=%d est_node_rows=%d (long caps %d/%d)", cost, rows, long_max_cost(), long_max_rows())
        raise ExecError("plan_too_broad")
    if not long and (cost > max_cost() or rows > max_node_rows()):
        log.info("nl2sql needs_long_run est_cost=%d est_node_rows=%d (fast caps %d/%d)", cost, rows, max_cost(), max_node_rows())
        raise LongRunNeeded(cost, rows)
    return cost, rows


def _cell(v: Any) -> Any:
    if isinstance(v, (bytes, bytearray, memoryview)):
        v = bytes(v).hex()
    if isinstance(v, str) and len(v.encode("utf-8", "replace")) > MAX_CELL_BYTES:
        return v.encode("utf-8", "replace")[:MAX_CELL_BYTES].decode("utf-8", "ignore") + "..."
    if isinstance(v, (list, tuple)):
        s = str(list(v))
        return s if len(s) <= MAX_CELL_BYTES else s[:MAX_CELL_BYTES] + "..."
    return v


def _repairable(exc: Exception) -> bool:
    return type(exc).__name__ in {"UndefinedColumnError", "PostgresSyntaxError", "AmbiguousColumnError"}


async def execute(pool: Any, guarded: GuardResult, budget: Optional[TurnBudget] = None) -> ExecResult:
    """EXPLAIN-gate then run ``guarded`` read-only. Raises ExecError(code, repairable)."""
    budget = budget if budget is not None else TurnBudget()
    if budget.selects >= MAX_SELECTS or budget.explains >= MAX_EXPLAINS:
        raise ExecError("turn_budget_exhausted")
    t0 = time.monotonic()
    try:
        conn_cm = pool.acquire(timeout=ACQUIRE_TIMEOUT_S)
        async with conn_cm as conn:
            async with conn.transaction(isolation="repeatable_read", readonly=True):
                await conn.execute(f"SET LOCAL statement_timeout = '{stmt_timeout_s()}s'")
                budget.explains += 1
                try:
                    plan = await asyncio.wait_for(conn.fetchval("EXPLAIN (FORMAT JSON) " + guarded.sql, *guarded.binds),
                                                  timeout=EXPLAIN_TIMEOUT_S)
                except asyncio.TimeoutError:
                    raise ExecError("explain_timeout") from None
                cost, est_rows = check_plan(plan)
                budget.selects += 1
                try:
                    columns, rows, reason = await _collect(conn, guarded, None)
                except Exception as exc:
                    if type(exc).__name__ == "QueryCanceledError":  # passed the fast caps but ran long
                        raise LongRunNeeded(cost, est_rows) from None
                    raise
    except ExecError:
        raise
    except asyncio.TimeoutError:
        raise ExecError("acquire_timeout") from None
    except Exception as exc:
        if type(exc).__name__ == "QueryCanceledError":
            raise ExecError("statement_timeout") from None
        raise ExecError(f"db_error:{type(exc).__name__}", _repairable(exc)) from None
    return ExecResult(columns, rows, bool(reason), reason, cost, est_rows, int((time.monotonic() - t0) * 1000))


async def _collect(conn: Any, guarded: GuardResult, timeout: Optional[float]) -> tuple:
    """Run the prepared query through a server-side cursor under the row/byte/cell caps."""
    rows: list = []
    total = 0
    reason = ""
    stmt = await conn.prepare(guarded.sql)
    columns = [a.name for a in stmt.get_attributes()]
    cur = stmt.cursor(*guarded.binds, prefetch=PREFETCH) if timeout is None else \
        stmt.cursor(*guarded.binds, prefetch=PREFETCH, timeout=timeout)
    async for rec in cur:
        if len(rows) >= min(MAX_ROWS, guarded.limit):
            reason = "row_cap"
            break
        row = [_cell(v) for v in rec.values()]
        total += sum(len(str(v)) for v in row) + 8 * len(row)
        if total > MAX_BYTES:
            reason = "byte_cap"
            break
        rows.append(row)
    return columns, rows, reason


async def execute_long(pool: Any, guarded: GuardResult, *, time_cap_s: float | None = None,
                       on_wait: Any = None) -> ExecResult:
    """Long tier: one query at a time, re-EXPLAINed against the long caps, ``long_timeout_s()`` statement timeout.
    Cancelling the awaiting task (client went away) cancels the query on the server. Raises ExecError.

    ``time_cap_s`` (the caller's remaining request time) bounds both the wait for the slot and the
    statement timeout, so a query is never started that its request cannot wait for; without it the
    fixed defaults apply. ``on_wait()`` is called once if the slot is taken and this call has to queue."""
    global _long_sem
    if _long_sem is None:
        _long_sem = asyncio.Semaphore(1)
    queue_wait = LONG_QUEUE_WAIT_S if time_cap_s is None else max(0.0, min(300.0, time_cap_s - 60.0))
    if time_cap_s is not None and time_cap_s < 60:
        raise ExecError("long_no_time")
    if _long_sem.locked() and on_wait is not None:
        try:
            on_wait()
        except Exception:
            pass
    waited_from = time.monotonic()
    try:
        await asyncio.wait_for(_long_sem.acquire(), timeout=max(0.001, queue_wait))
    except asyncio.TimeoutError:
        raise ExecError("long_busy") from None
    t0 = time.monotonic()
    limit = long_timeout_s()
    if time_cap_s is not None:
        left = time_cap_s - (t0 - waited_from)
        if left < 30:
            _long_sem.release()
            raise ExecError("long_no_time")
        limit = max(30, min(limit, int(left)))
    try:
        async with pool.acquire(timeout=ACQUIRE_TIMEOUT_S) as conn:
            async with conn.transaction(isolation="repeatable_read", readonly=True):
                await conn.execute(f"SET LOCAL statement_timeout = '{limit}s'")
                await conn.execute(f"SET LOCAL work_mem = '{long_work_mem_mb()}MB'")
                try:
                    plan = await asyncio.wait_for(conn.fetchval("EXPLAIN (FORMAT JSON) " + guarded.sql, *guarded.binds),
                                                  timeout=EXPLAIN_TIMEOUT_S)
                except asyncio.TimeoutError:
                    raise ExecError("explain_timeout") from None
                cost, est_rows = check_plan(plan, long=True)
                columns, rows, reason = await _collect(conn, guarded, limit + 10)
    except ExecError:
        raise
    except asyncio.TimeoutError:
        raise ExecError("long_timeout") from None
    except Exception as exc:
        if type(exc).__name__ == "QueryCanceledError":
            raise ExecError("long_timeout") from None
        if type(exc).__name__ == "ConfigurationLimitExceededError":  # temp_file_limit on the reader role
            raise ExecError("long_temp_limit") from None
        raise ExecError(f"db_error:{type(exc).__name__}") from None
    finally:
        _long_sem.release()
    return ExecResult(columns, rows, bool(reason), reason, cost, est_rows, int((time.monotonic() - t0) * 1000))
