"""Stage 3 router: Class B (NL2SQL aggregate) and Class C (bounded multi-evidence loop).

Integrator contract (wire into /api/chat after Stage 2 returns None, only when env
``ADSB_CHAT_NL2SQL_ENABLED`` is true)::

    ans = await try_stage3(message, selected_hex, app_pool)   # HarnessAnswer | None

``None`` => use the legacy LLM path. Never raises for ordinary failures. Routing is deterministic
(no LLM): the message is matched against fixed patterns only. ``as_of`` is captured once and the
whole call is bounded by ``asyncio.wait_for(..., TOTAL_TIMEOUT_S)``. Logs carry reason codes only.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, Optional

from . import HarnessAnswer
from .classifier import (_CAL_WINDOW, _COMMERCIAL, _DEICTIC, _INJECTION, _PREP_REGION, _REGION_WORDS, _TIME_REL, _TIME_REL_ONE,
                         HEX_RE, Entity, extract_entities, parse_window)

log = logging.getLogger("adsb.chat_harness.stage3")
TOTAL_TIMEOUT_S = 25.0
INNER_DEADLINE_S = 22.0  # leaves room for the deterministic fallback before the hard cap
MAX_MESSAGE_CHARS = 400

_AGG = re.compile(
    r"\b(how many|number of|count|counts|top\s+\d+|top\s+(?:ten|five|three)|rank(?:ed|ing)?|most|least|busiest|"
    r"per|by\s+(?:category|type|callsign|day|hour|country|model|severity)|group(?:ed)?\s+by|breakdown|"
    r"distribution|average|avg|total|compare|versus|vs)\b", re.I)
_AGG_GROUPING = re.compile(r"\b(per|by\s+\w+|group(?:ed)?\s+by|breakdown|distribution|top\s+\w+|rank\w*|busiest|most|least|average|avg)\b", re.I)
_AGG_NOUN = re.compile(r"\b(aircrafts?|aeroplanes?|airplanes?|planes?|flights?|callsigns?|anomal(?:y|ies)|observations?|"
                       r"squawks?|helicopters?|drones?|uavs?|milit(?:a)?ry|miltary|private|types?|models?|categories|category|"
                       r"events?|zones?)\b", re.I)

_ANALYTIC = re.compile(r"\b(why|how come|assess|assessment|analy[sz]e|analysis|threat|risk|suspicious|unusual|abnormal|"
                       r"intent|intention|likely|explain|interpret|normal|odd|strange|concerning|worrying)\b", re.I)
_BRIEF = re.compile(r"\b(full brief|brief(?:ing)?|full report|overview|everything|full picture|dossier|profile summary|"
                    r"complete picture|all (?:you )?(?:know|information|info)|summary)\b", re.I)
_KINDS = {
    "status": re.compile(r"\b(status|where|position|altitude|speed|squawk\w*|last seen|currently|tracking|details|doing)\b", re.I),
    "history": re.compile(r"\b(history|historical|observations?|activity|movements?|what happened|happened|flew|flown|today|yesterday)\b", re.I),
    "anomalies": re.compile(r"\b(anomal(?:y|ies)|flagged|alerts?|unusual|abnormal|odd|strange)\b", re.I),
    "pol": re.compile(r"\b(pol|pattern[- ]of[- ]life|baseline|normal behaviou?r|usual)\b", re.I),
    "prediction": re.compile(r"\b(predict\w*|forecast\w*|projected|heading next|where.{0,12}going)\b", re.I),
}
_COMPARE_TO = re.compile(r"\b(?:compared|relative|similar|according|due|next|close|prior|up)\s+to\s+(?:its|his|her|their|the|this|that|normal|usual|baseline|expected)\b", re.I)
_TOOL_ORDER = ["anomalies", "pol", "history", "prediction"]  # priority when more than 2 kinds are implied


def _aggregate_ok(msg: str, as_of: datetime, window) -> bool:
    if not _AGG.search(msg) or not _AGG_NOUN.search(msg):
        return False
    return window is not None or bool(_CAL_WINDOW.search(msg)) or bool(_AGG_GROUPING.search(msg))


_RECORDED_BORDER = re.compile(r"\bborder(?:[- ]zone)?\s+events?\b|\b(?:per|by)\s+zones?\b", re.I)


def route(message: Any, selected_hex: Optional[str], as_of: datetime) -> Optional[tuple[str, Any]]:
    """('B', None) | ('C', (Entity, hint_kinds)) | None."""
    if not isinstance(message, str):
        return None
    msg = " ".join(message.split())
    if not msg or len(msg) > MAX_MESSAGE_CHARS:
        return None
    if _INJECTION.search(msg) or _COMMERCIAL.search(msg):
        return None
    # Class B spans are enforced per view by the SQL guard (366 d for history, anomalies and border events);
    # cost, not the window, decides between the fast and the long tier.
    window, ok = parse_window(msg, as_of, max_hours=366 * 24)
    if not ok:
        return None
    stripped = _TIME_REL.sub(" ", _TIME_REL_ONE.sub(" ", msg))
    ents = extract_entities(stripped)
    if len(ents) > 1:
        return None
    entity: Optional[Entity] = ents[0] if ents else None
    sel = (selected_hex or "").strip()
    if entity is None and _DEICTIC.search(msg) and HEX_RE.match(sel):
        entity = Entity("hex", sel.lower())
    probe = stripped
    if entity is not None:
        probe = re.sub(re.escape(entity.value), " ", probe, flags=re.I)
    probe = _COMPARE_TO.sub(" ", probe)  # "compared to its pattern of life" is not a place
    # "border (zone) events" / "per zone" name stored border_event records and their zone column,
    # not a geographic filter; real place words ("near", country names) are still rejected.
    probe = _RECORDED_BORDER.sub(" ", probe)
    probe = _CAL_WINDOW.sub(" ", probe)  # "in september" is a time, not a place
    if _REGION_WORDS.search(probe) or _PREP_REGION.search(probe):
        return None  # no approved geometry: regional questions stay on the legacy path
    if entity is None:
        return ("B", None) if _aggregate_ok(msg, as_of, window) else None
    if _CAL_WINDOW.search(msg):
        return None  # Class C tools take rolling windows only; the legacy path reads per-date history

    kinds = [k for k, rx in _KINDS.items() if rx.search(stripped)]
    if _AGG.search(msg) and re.search(r"\b(how many|count|number of)\b", msg, re.I) and len(kinds) < 2:
        return None  # "how many flights did X make": not a multi-evidence question
    if _BRIEF.search(stripped):
        for k in ("status", "anomalies", "pol"):
            if k not in kinds:
                kinds.append(k)
    if "what happened" in msg.lower() and "anomalies" not in kinds:
        kinds.append("anomalies")
    analytic = bool(_ANALYTIC.search(stripped))
    if analytic:
        for k in ("anomalies", "pol"):
            if k not in kinds:
                kinds.append(k)
    distinct = {k for k in kinds}
    if len(distinct) < 2 and not analytic:
        return None
    hint = [k for k in _TOOL_ORDER if k in distinct][:2]
    return ("C", (entity, hint))


def _class_b_refusal(code: str, as_of: datetime) -> HarnessAnswer:
    """Truthful answer for an aggregate the guarded SQL path declined (no data is invented)."""
    if code in ("exec:plan_too_broad", "plan_too_broad"):
        text = ("I wrote a query for this, but the database estimates it would scan more than even the long-query "
                "limit allows, so I didn't run it. Adding a filter (an aircraft category, type, callsign or country) "
                "would make it small enough to run.")
    elif code == "guard:window_too_large":
        text = "Stored history covers at most the last year, so I can't count over a period longer than that."
    elif code in ("long_timeout", "exec:statement_timeout"):
        text = ("The query ran for the full long-query limit and was cancelled before it finished, so no figure was "
                "computed. Adding a filter (an aircraft category, type, callsign or country) would make it faster.")
    elif code == "long_temp_limit":
        text = ("The query needed more temporary working space than the read-only chat account is allowed, so the "
                "database stopped it and no figure was computed. Adding a filter (an aircraft category, type, callsign "
                "or country) would make it small enough.")
    elif code == "long_busy":
        text = "Another long query is still running. Please ask again in a few minutes."
    elif code in ("reader_pool_unavailable", "llm_unavailable"):
        text = ("The aggregate-query service is temporarily unavailable, so I can't compute that figure right now. "
                "Please try again shortly.")
    else:
        text = ("I couldn't build a query for that which passes the safety checks (only approved views, columns, "
                "functions and a bounded time window are allowed). Try rephrasing it as a count or top-N over an "
                "explicit time window, e.g. \"top 5 aircraft types by distinct aircraft in the last 6 hours\".")
    return HarnessAnswer(text=text, intent="class_b_declined", tool=f"nl2sql_refusal:{code}", as_of_utc=as_of,
                         rows=0, truncated=False)


KEEPALIVE_S = 10.0


def _long_notice(lr) -> str:
    from .nl2sql.executor import long_timeout_s
    from .tools import ts
    w = lr.plan.window
    span = f"{ts(w.start)} to {ts(w.end)}" if lr.guarded.window_used else "the current data"
    return (f"_Running a long query over {span}: the database estimates scanning about {int(lr.est_rows):,} rows, "
            f"so this can take a few minutes (limit {long_timeout_s() // 60} min)..._\n\n")


async def _long_stream(lr, notice: str):
    """Yield the notice, keep-alive ticks (None) while the long query runs, then the result or a truthful failure.
    Closing the stream (client went away) cancels the query."""
    from .nl2sql.executor import ExecError
    yield notice
    t0 = time.monotonic()
    task = asyncio.ensure_future(lr.run())
    code = "ok"
    try:
        while not task.done():
            await asyncio.wait({task}, timeout=KEEPALIVE_S)
            if not task.done():
                yield None
        try:
            text = task.result().text
        except ExecError as e:
            code = e.code
            text = _class_b_refusal(e.code, lr.as_of).text
        except Exception as e:
            code = f"unexpected:{type(e).__name__}"
            text = _class_b_refusal("unknown", lr.as_of).text
    finally:
        if not task.done():
            task.cancel()
            code = "cancelled"
        log.info("stage3 B long_run result=%s ms=%d", code, (time.monotonic() - t0) * 1000)
    yield text


async def _run(message: str, selected_hex: Optional[str], app_pool, as_of: datetime, t0: float) -> Optional[HarnessAnswer]:
    r = route(message, selected_hex, as_of)
    if r is None:
        return None
    cls, ctx = r
    if cls == "B":
        try:
            from .nl2sql import answer_aggregate
            try:
                from .nl2sql import LongRun
            except ImportError:  # a stubbed nl2sql without the long tier
                LongRun = ()
            from .reader_pool import get_reader_pool
        except Exception as exc:
            log.warning("stage3 B unavailable reason=import %s", type(exc).__name__)
            return None
        reader = await get_reader_pool()
        if reader is None:
            log.warning("stage3 B unavailable reason=no_reader_pool")
            return _class_b_refusal("reader_pool_unavailable", as_of)
        skipped: list[str] = []
        res = await answer_aggregate(" ".join(message.split())[:300], as_of=as_of, reader_pool=reader,
                                     on_skip=skipped.append)
        if res is None:
            # Plan §17: once routed to Class B, a policy/cost/role denial is answered here and never
            # silently handed to the legacy LLM path; only "this is not an aggregate" falls through.
            code = skipped[0] if skipped else "unknown"
            return None if code in ("not_aggregate", "bad_question") else _class_b_refusal(code, as_of)
        if isinstance(res, LongRun):
            notice = _long_notice(res)
            return HarnessAnswer(text=notice, intent="class_b_long", tool="nl2sql_long", as_of_utc=as_of, rows=0,
                                 truncated=False, stream=lambda: _long_stream(res, notice))
        return HarnessAnswer(text=res.text, intent="class_b_aggregate", tool=res.tool, as_of_utc=as_of, rows=res.rows, truncated=res.truncated)
    if app_pool is None:
        return None
    entity, hint = ctx
    from .orchestrator import run_class_c
    res = await run_class_c(" ".join(message.split()), entity, app_pool, as_of=as_of, hint_kinds=hint, reader_pool=None,
                            deadline=t0 + INNER_DEADLINE_S)
    if res is None:
        return None
    log.info("stage3 C ok llm_calls=%s tools=%s selects=%s synth=%s timings=%s", res.llm_calls, ",".join(res.tools_run),
             res.selects, res.synthesized, res.timings_ms)
    return HarnessAnswer(text=res.text, intent="class_c_evidence", tool=res.tool, as_of_utc=as_of, rows=res.rows, truncated=res.truncated)


async def try_stage3(message: str, selected_hex: Optional[str], app_pool, *, now: Optional[datetime] = None) -> Optional[HarnessAnswer]:
    as_of = now or datetime.now(timezone.utc)
    if as_of.tzinfo is None:
        as_of = as_of.replace(tzinfo=timezone.utc)
    as_of = as_of.astimezone(timezone.utc)
    t0 = time.monotonic()
    try:
        return await asyncio.wait_for(_run(message, selected_hex, app_pool, as_of, t0), TOTAL_TIMEOUT_S)
    except asyncio.TimeoutError:
        log.warning("stage3 failed reason=timeout")
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        log.warning("stage3 failed reason=%s", type(exc).__name__)
    return None
