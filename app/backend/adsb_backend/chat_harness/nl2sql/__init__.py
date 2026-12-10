"""Class B: constrained NL2SQL for flexible aggregates (plan §8).

``answer_aggregate`` = one planner LLM call -> server-resolved window -> pglast guard -> EXPLAIN-gated read-only
execution on the ``adsb_chat_reader`` pool -> Markdown. It returns ``None`` (never raises) when the question is not
an aggregate, the reader pool or the LLM is unavailable, or the planner/guard/executor fails; the caller then falls
through to the next path. Logs carry reason codes and timings only (no question text, SQL or values).

Env: ADSB_HARNESS_DATABASE_URL (reader DSN), LLM_BASE/LLM_BASE_URL, LLM_MODEL; optional tuning
ADSB_NL2SQL_MAX_COST / ADSB_NL2SQL_MAX_ROWS / ADSB_NL2SQL_STMT_TIMEOUT_S (see executor.py).
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Optional

from ..tools import ToolResult, md, ts
from . import catalog as cat
from .executor import ExecError, LongRunNeeded, TurnBudget, execute, execute_long
from .guard import GuardError, GuardResult, validate
from .planner import IST, Plan, PlanError, plan_question, question_window

log = logging.getLogger("adsb.chat_harness.nl2sql")
__all__ = ["answer_aggregate", "LongRun", "CATALOG_VERSION"]
CATALOG_VERSION = cat.CATALOG_VERSION
SHOWN_ROWS = 50

_UNIT = {
    "history_observation": "observation rows (one stored telemetry sample each; not flights, sessions or unique aircraft)",
    "live_aircraft": "current-state aircraft rows (one per aircraft)",
    "recorded_anomaly": "recorded anomaly rows (stored alerts, not verified incidents)",
    "border_event": "stored border-zone event rows (not proof of a border crossing)",
    "prediction": "prediction rows (model output, not observed positions)",
    "pol_profile": "pattern-of-life profile rows",
    "airport": "airport reference rows",
    "aircraft_registry": "registry rows",
}


def _derived_metric(g: GuardResult) -> str:
    sql = g.sql.lower()
    parts = []
    if "count(distinct hex)" in sql or "count(distinct h.hex)" in sql or re.search(r"count\(distinct \w+\.hex\)", sql):
        parts.append("COUNT(DISTINCT hex) = unique aircraft (ICAO24)")
    if re.search(r"count\(\*\)|count\((?!distinct)", sql):
        parts.append("COUNT(*) = " + "; ".join(_UNIT[v] for v in g.views[:2]))
    for fn, label in (("sum(", "SUM"), ("avg(", "AVG"), ("min(", "MIN"), ("max(", "MAX")):
        if fn in sql:
            parts.append(f"{label} over the stated column")
    return "; ".join(parts) or "values as selected"


_CELL_BAD = re.compile(r"[\x00-\x1f\x7f|`*<>\[\]]")


def _cell(v: Any, limit: int = 80) -> str:
    """Markdown-safe cell text that keeps underscores (md() would turn identifiers into words)."""
    if v is None or v == "":
        return "-"
    t = _CELL_BAD.sub(" ", str(v)).strip()
    return (t[:limit] + "...") if len(t) > limit else (t or "-")


def _fmt(v: Any) -> str:
    if v is None:
        return "-"
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, int):
        return f"{v:,}"
    if isinstance(v, (float, Decimal)):
        f = float(v)
        return f"{f:,.0f}" if f == int(f) and abs(f) < 1e15 else f"{f:,.2f}"
    if isinstance(v, datetime):
        if v.tzinfo is None:
            v = v.replace(tzinfo=timezone.utc)
        return v.astimezone(IST).strftime("%Y-%m-%d %H:%M IST")
    if isinstance(v, date):
        return v.isoformat()
    return _cell(v, 80)


def format_answer(plan: Plan, g: GuardResult, res, *, as_of: datetime) -> ToolResult:
    shown = res.rows[:SHOWN_ROWS]
    lines = []
    if res.columns:
        lines.append("| " + " | ".join(_cell(c, 40) for c in res.columns) + " |")
        lines.append("|" + "|".join("---" for _ in res.columns) + "|")
        for r in shown:
            lines.append("| " + " | ".join(_fmt(v) for v in r) + " |")
    if not res.rows:
        lines.append("No rows matched in the available source/window (this is not proof that nothing happened).")
    lines.append("")
    lines.append(f"- Metric: {_derived_metric(g)}" + (f". Planner definition: {md(plan.metric_definition, 200)}" if plan.metric_definition else ""))
    if plan.unit:
        lines.append(f"- Unit: {md(plan.unit, 80)}")
    if g.window_used:
        s, e = plan.window.start, plan.window.end
        lines.append(f"- Window (start inclusive, end exclusive): {ts(s)} to {ts(e)} ({plan.window.label})")
    else:
        lines.append(f"- Window: current state as of {ts(as_of)} (no history window)")
    lines.append("- Source views: " + ", ".join(f"adsb_chat.{v}" for v in g.views) + f" (catalog {cat.CATALOG_VERSION}; as of {ts(as_of)})")
    note = f"- Rows: {len(res.rows)} returned" + (f", {len(shown)} shown" if len(shown) < len(res.rows) else "")
    if res.truncated:
        note += f"; result truncated ({res.truncated_reason})"
    elif len(res.rows) >= g.limit:
        note += f"; limited to {g.limit} rows, more may exist"
    lines.append(note)
    if g.window_used or res.columns:
        lines.append("- All times are IST.")
    for c in cat.caveats_for(g.views):
        lines.append(f"- Caveat: {c}")
    return ToolResult(tool="nl2sql_aggregate", text="\n".join(lines), rows=len(res.rows), truncated=bool(res.truncated or len(res.rows) >= g.limit))


async def answer_aggregate(question: str, *, as_of: datetime, reader_pool=None, complete_json=None,
                           on_skip=None) -> "ToolResult | LongRun | None":
    """`on_skip(code)` (optional) receives the reason code whenever None is returned. A ``LongRun`` means the
    query is planned and guarded but needs the long tier: the caller decides how to run it (``await lr.run()``)."""
    t0 = time.monotonic()
    code = "ok"
    try:
        out = await _run(question, as_of, reader_pool, complete_json)
        if isinstance(out, LongRun):
            code = "long_run"
        return out
    except _Skip as s:
        code = s.code
        return None
    except Exception as exc:  # contract: never raises
        code = f"unexpected:{type(exc).__name__}"
        return None
    finally:
        log.info("nl2sql result=%s ms=%d", code, int((time.monotonic() - t0) * 1000))
        if code not in ("ok", "long_run") and on_skip is not None:
            try:
                on_skip(code)
            except Exception:
                pass


@dataclass
class LongRun:
    """A guarded, planned query that is over the fast tier: ``answer_aggregate`` returns this instead of refusing.
    ``run()`` executes it on the long tier and returns the formatted ToolResult (raises ExecError)."""
    plan: Plan
    guarded: GuardResult
    est_cost: float
    est_rows: float
    as_of: datetime
    pool: Any

    async def run(self) -> ToolResult:
        res = await execute_long(self.pool, self.guarded)
        out = format_answer(self.plan, self.guarded, res, as_of=self.as_of)
        out.text += f"\n- Query time: {res.ms / 1000:.1f} s (long query)"
        return out


class _Skip(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


async def _run(question, as_of, reader_pool, complete_json) -> ToolResult:
    if not isinstance(question, str) or not (3 <= len(question.strip()) <= 800):
        raise _Skip("bad_question")
    if as_of.tzinfo is None:
        as_of = as_of.replace(tzinfo=timezone.utc)
    as_of = as_of.astimezone(timezone.utc)
    pool = reader_pool
    if pool is None:
        from ..reader_pool import get_reader_pool

        pool = await get_reader_pool()
    if pool is None:
        raise _Skip("reader_pool_unavailable")
    if complete_json is None:
        from .. import llm

        complete_json = llm.complete_json
        unavailable = llm.LLMUnavailable
    else:
        from ..llm import LLMUnavailable as unavailable
    views = cat.select_subset(question)
    budget = TurnBudget()
    plan: Optional[Plan] = None
    repair = None
    fixed = question_window(question, as_of)  # a window stated in the question wins over the model's
    for attempt in (0, 1):
        try:
            plan = await plan_question(question, views, as_of, complete_json, repair=repair, fixed_window=fixed)
        except unavailable:
            raise _Skip("llm_unavailable") from None
        except PlanError as e:
            raise _Skip(f"plan:{e.code}") from None
        if plan is None:
            raise _Skip("not_aggregate")
        fixed = (plan.window, plan.window_kind)
        try:
            g = validate(plan.sql, window=(plan.window.start, plan.window.end), model_binds=plan.binds)
        except GuardError as e:
            if attempt == 0 and e.repairable:
                repair = (plan.sql, e.code)
                continue
            raise _Skip(f"guard:{e.code}") from None
        try:
            res = await execute(pool, g, budget)
        except LongRunNeeded as e:
            return LongRun(plan, g, e.est_cost, e.est_rows, as_of, pool)
        except ExecError as e:
            if attempt == 0 and e.repairable:
                repair = (plan.sql, "column_or_syntax_error")
                continue
            raise _Skip(f"exec:{e.code}") from None
        return format_answer(plan, g, res, as_of=as_of)
    raise _Skip("repair_exhausted")
