"""End-to-end orchestration of the analytics (Flow 2) pipeline.

Flow (two LLM touchpoints; everything factual is deterministic):

  1. Extractor agent (LLM) classifies the question into ONE analytics intent and
     fills a few typed params -- never SQL, never a number.
  2. build_route() (deterministic) validates those params, resolves any region
     name against the real DB, and selects ONE fixed SQL template.
  3. run_plan() (deterministic) executes that template read-only.
  4. formatter.render() (deterministic) builds the exact answer -- numbers, units,
     dates, tables. THIS is the source of truth the user sees.
  5. Summarizer agent (LLM, ON by default) rephrases that answer into the best
     natural-language summary. It is given the finished answer and constrained to
     preserve every value; a code-side value check (`_values_dropped`) discards
     its output and falls back to the deterministic answer if any number/date
     drifts. So the summarizer can improve wording but can NEVER change a value.

Concurrency: a FRESH extractor/summarizer agent is built per call. Yukta's
Agent.messages is a shared mutable list with no locking, so reusing one instance
across concurrent requests (the API serves them on background threads) can
interleave conversations even with reset_conversation=True.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Callable, Dict, Optional, Set

from geoint.modules.assistant.infrastructure.config import PipelineConfig, load_config
from geoint.modules.assistant.infrastructure.db import LocationNotFoundError, infer_location_name, run_plan
from geoint.modules.assistant.application.extractor import build_extractor_agent
from geoint.modules.assistant.application.formatter import render as format_result
from geoint.modules.assistant.application.router import RoutingError, build_route
from geoint.modules.assistant.application.summarizer import build_summarizer_agent

logger = logging.getLogger(__name__)

# Value tokens the summarizer must preserve verbatim: decimal/integer numbers
# (7.88, 17.5, 51) and ISO dates (2025-04-25). Words/region names are NOT checked
# -- rewording prose is allowed; only the hard values must survive unchanged.
_NUM_RE = re.compile(r"\d{4}-\d{2}-\d{2}|\d+(?:\.\d+)?")
_EXPLICIT_ISO_DATE_RE = re.compile(r"(?<!\d)(20\d{2}-\d{1,2}-\d{1,2})(?!\d)")
_REGION_GROUP_ALIASES = (
    ("eastern ladakh", "eastern ladakh"),
    ("bhutan border regions", "bhutan border regions"),
)
_MONTH_NAMES = {
    name.lower(): number for number, name in enumerate(
        ("", "January", "February", "March", "April", "May", "June",
         "July", "August", "September", "October", "November", "December")
    ) if name
}


def _value_tokens(text: str) -> Set[str]:
    """Numeric/date value tokens in `text`, normalized so equivalent numbers
    compare equal regardless of trailing-zero formatting (0.70 == 0.7 == 0.700)
    while genuinely different values (0.70 vs 0.99) do not. Dates kept as-is."""
    out: Set[str] = set()
    for tok in _NUM_RE.findall(text or ""):
        if "-" in tok:  # ISO date -> keep verbatim
            out.add(tok)
            continue
        try:
            out.add(repr(float(tok)))  # 0.70 -> '0.7', 51 -> '51.0'
        except ValueError:
            out.add(tok)
    return out


def _values_dropped(source: str, candidate: str) -> Set[str]:
    """Normalized value tokens present in `source` (deterministic answer) but
    missing from `candidate` (LLM summary). Empty => summary preserved every
    value. A changed value (0.70 -> 0.99) shows up as a dropped token, so it is
    caught; harmless reformatting (0.70 -> 0.7) is not."""
    return _value_tokens(source) - _value_tokens(candidate)


def _enforce_explicit_day_intent(user_query: str, intent_obj: Dict[str, Any]) -> Dict[str, Any]:
    """Prevent a full calendar date from being downgraded to a year query.

    LLM extraction is useful for intent classification, but a literal ISO day
    in the user's message is deterministic evidence.  In particular, phrases
    such as ``"September month 2026-09-25"`` have occasionally been classified
    as ``year=2026``; that caused the router to return an unrelated old event.
    A location-specific question with one literal day is therefore routed as a
    single-date detail/coverage query and the exact-date resolver handles it.
    """
    if intent_obj.get("date"):
        return intent_obj
    matches = _EXPLICIT_ISO_DATE_RE.findall(user_query or "")
    if len(matches) != 1:
        return intent_obj
    location_name = str(intent_obj.get("location_name") or "").strip()
    query_lower = (user_query or "").lower()
    if not location_name and not re.search(r"\b(region|area|location|site)\b", query_lower):
        return intent_obj
    guarded = dict(intent_obj)
    guarded["date"] = matches[0]
    for key in ("year", "year_from", "year_to", "year_a", "year_b"):
        guarded[key] = None
    if any(word in query_lower for word in ("cloud", "snow", "coverage")):
        guarded["intent"] = "coverage_detail"
    else:
        guarded["intent"] = "region_detail"
    return guarded


def _enforce_region_group_intent(user_query: str, intent_obj: Dict[str, Any]) -> Dict[str, Any]:
    """Keep broad geographic questions out of the single-location resolver.

    The extractor is instructed about these groups, but this small deterministic
    guard makes queries such as "Eastern Ladakh in 2023" reliable even when the
    model emits a generic ``region_detail`` intent or omits the month number.
    """
    text = str(user_query or "").lower()
    if intent_obj.get("location_name") or intent_obj.get("region_group"):
        return intent_obj
    matched = next(((phrase, canonical) for phrase, canonical in _REGION_GROUP_ALIASES if phrase in text), None)
    if matched is None:
        return intent_obj
    _, canonical = matched
    guarded = dict(intent_obj)
    guarded.update({"intent": "rank_regions", "region_group": canonical, "order": guarded.get("order") or "desc"})
    year_match = re.search(r"\b(20\d{2})\b", text)
    if year_match and not guarded.get("year"):
        guarded["year"] = int(year_match.group(1))
    if not guarded.get("month"):
        for name, number in _MONTH_NAMES.items():
            if re.search(rf"\b{re.escape(name)}\b", text):
                guarded["month"] = number
                break
    if guarded.get("limit") is None:
        guarded["limit"] = 50 if re.search(r"\ball\b", text) else 5
    return guarded


class PipelineError(RuntimeError):
    pass


class SatelliteAnalyticsPipeline:
    def __init__(self, config: Optional[PipelineConfig] = None):
        self.config = config or load_config()
        logger.info(
            "Initializing analytics pipeline: model=%r base_url=%r db_path=%r llm_summary=%s",
            self.config.llm.model_name, self.config.llm.base_url, self.config.db.db_path,
            self.config.llm_summary_enabled,
        )

    @staticmethod
    def _extract_intent(run_result: Dict[str, Any]) -> Dict[str, Any]:
        for call in reversed(run_result.get("tool_calls") or []):
            if call.get("tool") == "classify_analytics_query":
                tool_result = call["result"]
                if not tool_result.get("success"):
                    raise PipelineError(f"Extractor tool call failed: {tool_result.get('error')}")
                return tool_result["result"]
        # Fallback 1: inspect raw response if model output tool call as text tokens
        raw_resp = str(run_result.get("response") or "")
        match = re.search(r"classify_analytics_query\{([^}]+)\}", raw_resp)
        if match:
            import json
            args_str = match.group(1).replace('<|"|>', '"').replace("'", '"')
            try:
                return json.loads("{" + args_str + "}")
            except Exception:
                intent_match = re.search(r'intent\s*:\s*["\']?([a-zA-Z0-9_]+)', args_str)
                if intent_match:
                    return {"intent": intent_match.group(1)}
        if run_result.get("success") is False and run_result.get("error"):
            logger.warning("Extractor agent reported error: %s; falling back to unknown intent", run_result['error'])
        return {"intent": "unknown"}

    def run(self, user_query: str, on_progress: Optional[Callable[[str], None]] = None) -> Dict[str, Any]:
        def progress(msg: str) -> None:
            if on_progress is not None:
                on_progress(msg)

        import uuid
        qid = uuid.uuid4().hex[:8]
        log = logging.getLogger("analytics_rag.trace")
        log.info("[%s] ===== NEW QUERY ===== %r", qid, user_query)
        log.info("[%s] config: llm_summary_enabled=%s model=%s db=%s", qid,
                 self.config.llm_summary_enabled, self.config.llm.model_name, self.config.db.db_path)

        progress("Understanding the question...")
        # Fresh agent per call -- see module docstring (concurrency).
        extractor_agent = build_extractor_agent(self.config.llm)
        try:
            extractor_result = extractor_agent.run(user_message=user_query, reset_conversation=True)
        except Exception as exc:
            log.exception("[%s] STAGE 1 extractor FAILED", qid)
            raise PipelineError(f"Could not understand the query: {exc}") from exc

        intent_obj = self._extract_intent(extractor_result)
        # Some model/tool backends return the correct analytics intent and date
        # but omit the copied location field. Recover only a unique canonical
        # catalog name from the user's text; this keeps routing deterministic
        # and prevents an otherwise valid live-date question from stopping at
        # "please name a region".
        if not intent_obj.get("location_name") and not (
            intent_obj.get("latitude") is not None and intent_obj.get("longitude") is not None
        ):
            try:
                inferred_name = infer_location_name(self.config.db, user_query)
            except Exception as exc:
                logger.warning("Could not infer omitted location name: %s", type(exc).__name__)
                inferred_name = None
            if inferred_name:
                intent_obj = dict(intent_obj)
                intent_obj["location_name"] = inferred_name
                log.info("[%s] recovered omitted location_name=%r from user text", qid, inferred_name)
        intent_obj = _enforce_explicit_day_intent(user_query, intent_obj)
        intent_obj = _enforce_region_group_intent(user_query, intent_obj)
        intent = (intent_obj.get("intent") or "unknown").strip()
        log.info("[%s] STAGE 1 extractor -> intent=%s params=%s", qid, intent, intent_obj)

        if intent == "unknown":
            log.info("[%s] intent=unknown; returning rephrase prompt", qid)
            return {
                "answer": (
                    "I couldn't map that to a supported analytics question. I can: rank "
                    "regions by change (incl. thresholds like '> 0.1 km2' or '> 1%'), give "
                    "the total change in a year or the highest-change year, report one "
                    "region's change or its trend across years, compare two named regions, "
                    "give total monitored area, list regions with no change, or rank "
                    "cloud/snow coverage. Could you rephrase?"
                ),
                "intent": intent_obj,
            }

        progress("Selecting the query template and resolving any region...")
        try:
            route = build_route(self.config.db, intent, intent_obj)
        except (RoutingError, LocationNotFoundError) as exc:
            log.warning("[%s] STAGE 2 routing returned user-facing message: %s", qid, exc)
            return {"answer": str(exc), "intent": intent_obj}
        log.info("[%s] STAGE 2 route -> template=%s resolved_location=%s notes=%s",
                 qid, route.plan.intent, route.resolved_location_name, route.notes)
        log.debug("[%s] STAGE 2 SQL:\n%s", qid, route.plan.sql)
        log.debug("[%s] STAGE 2 SQL params: %s", qid, route.plan.params)

        progress("Querying the results database...")
        try:
            rows = run_plan(self.config.db, route.plan)
        except Exception as exc:
            log.exception("[%s] STAGE 3 run_plan FAILED for template=%s", qid, route.plan.intent)
            raise PipelineError(f"The analytics query failed to run: {exc}") from exc
        # Control 3 (defence in depth): the plan already ran on region-scoped data; drop anything that still carries an
        # out-of-scope location before it can reach the formatter, summariser or the LLM.
        from geoint.sdk import scope as _scope
        rows = _scope.filter_rows(rows) if rows and "location_id" in rows[0] else rows
        log.info("[%s] STAGE 3 rows=%d", qid, len(rows))
        for i, r in enumerate(rows[:20]):
            log.debug("[%s] STAGE 3 row[%d]: %s", qid, i, dict(r))

        result_obj = {
            "query": user_query,
            # IMPORTANT: use the TEMPLATE's intent (route.plan.intent), not the raw
            # classification `intent`. A "rank_regions" question with a specific date
            # routes to the "rank_regions_on_date" template; the formatter branches on
            # this, so using the raw intent sent it down the wrong (region-total) branch
            # and dropped the changed-area figure.
            "intent": route.plan.intent,
            "classified_intent": intent,
            "description": route.plan.description,
            "resolved_location_name": route.resolved_location_name,
            "resolved_location_lat": route.resolved_location_lat,
            "resolved_location_lon": route.resolved_location_lon,
            "row_count": len(rows),
            "rows": rows,
            "notes": route.notes,
        }

        progress("Formatting the results...")
        # Source of truth: DETERMINISTIC code builds the exact numbers/units/dates/
        # tables, plus transparency notes (summed-over-period, coordinate match,
        # snapped date). The user-facing answer never depends on the LLM here.
        deterministic_answer = format_result(result_obj, route.notes)
        log.info("[%s] STAGE 4 deterministic answer:\n%s", qid, deterministic_answer)

        # LLM summary (ON by default) rephrases the deterministic answer. It is a
        # rephraser, not a calculator, and we VERIFY it: every value token in the
        # deterministic answer must survive in the LLM output, else we fall back.
        answer = deterministic_answer
        # Keep large tables deterministic.  The formatter already produces a
        # complete, bounded result; a second LLM pass over 30--60 rows adds
        # latency without improving correctness.
        use_summary = (
            self.config.llm_summary_enabled
            and len(rows) <= max(0, int(self.config.llm_summary_max_rows))
        )
        if use_summary:
            log.info("[%s] STAGE 5 LLM summary ENABLED; invoking summarizer", qid)
            try:
                llm_answer = self._summarize(user_query, deterministic_answer)
                log.info("[%s] STAGE 5 LLM raw output:\n%s", qid, llm_answer)
                missing = _values_dropped(deterministic_answer, llm_answer)
                if llm_answer and not missing:
                    answer = llm_answer
                    log.info("[%s] STAGE 5 LLM summary ACCEPTED (all values preserved)", qid)
                else:
                    log.warning(
                        "[%s] STAGE 5 LLM summary REJECTED; missing/changed values=%s -> using deterministic",
                        qid, sorted(missing)[:8])
                    answer = deterministic_answer
            except Exception:
                log.exception("[%s] STAGE 5 LLM summary FAILED -> using deterministic", qid)
                answer = deterministic_answer
        else:
            reason = "configuration" if not self.config.llm_summary_enabled else f"row_count={len(rows)}"
            log.info("[%s] STAGE 5 LLM summary skipped (%s); using deterministic answer", qid, reason)

        log.info("[%s] ===== FINAL ANSWER =====\n%s", qid, answer)
        return {
            "answer": answer,
            "answer_deterministic": deterministic_answer,
            "intent": intent_obj,
            "sql": route.plan.sql,
            "sql_params": route.plan.params,
            "rows": rows,
            "result": result_obj,
            "qid": qid,
        }

    def _summarize(self, user_query: str, deterministic_answer: str) -> str:
        prompt = (
            f"User question:\n{user_query}\n\n"
            "Correct, already-formatted answer (preserve every value/date/table row "
            "exactly; you may only improve wording):\n"
            f"{deterministic_answer}\n\n"
            "Return the best natural-language summary of this answer."
        )
        # Fresh summarizer per call -- see module docstring (concurrency).
        summarizer_agent = build_summarizer_agent(self.config.llm)
        response = summarizer_agent.invoke(prompt, use_llm=True)
        return response if isinstance(response, str) else response.get("response", "")


def run_pipeline(user_query: str, config: Optional[PipelineConfig] = None,
                 on_progress: Optional[Callable[[str], None]] = None) -> Dict[str, Any]:
    return SatelliteAnalyticsPipeline(config=config).run(user_query, on_progress=on_progress)
