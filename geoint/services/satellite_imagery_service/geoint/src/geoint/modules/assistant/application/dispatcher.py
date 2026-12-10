"""Front-door dispatcher: routes a query to Flow 1 (live), Flow 2 (analytics),
or -- in hybrid mode only -- Flow 3 (general knowledge).

This is the single entrypoint a UI calls. It does NOT answer anything itself; it
runs one tiny LLM classification ("is this a live change-detection request for one
region+time, an analytics question over stored results, or [hybrid mode only] a
general-knowledge question?") and delegates to the matching pipeline. Everything
factual still happens inside the chosen pipeline under the same no-generative-SQL
/ no-model-arithmetic guarantees.

Design choice: the pipelines stay fully independent (separate extractors, separate
templates/resolvers, separate summarizers). The dispatcher is a thin selector so
that no flow's guarantees are diluted by another.

  live      -> Flow 1: SatelliteChangeRAGPipeline (live_pipeline, this package) [runs the CD model]
  analytics -> Flow 2: SatelliteAnalyticsPipeline (this package)                [reads stored data]
  general   -> Flow 3: GeneralPipeline (general.py, this package)  [hybrid mode only; no DB/model]
  greeting  -> canned GEOINT_WELCOME_MESSAGE (this module)         [hybrid mode only; no LLM call]

Engines: `ASSISTANT_ENGINE=agent` (default) answers with the unified tool-calling
agent (agent.py) and falls back to the legacy chain below if the agent fails;
`ASSISTANT_ENGINE=legacy` uses only the legacy chain.

`mode="change_detection"` (the default) is the ENTIRE original behavior,
byte-for-byte: the dispatch prompt and its allowed flow set are exactly what
they were before Flow 3 existed, so a caller that never passes `mode` sees no
change whatsoever. `mode="hybrid"` is strictly additive -- it only widens the
set of flows the classifier may pick from.
"""
from __future__ import annotations

import logging
import os
import re
from typing import Any, Callable, Dict, Optional

from yukta import AgentConfig, SystemPrompt, Tool, ToolParameter, ToolProcessor, ToolType, create_agent

from geoint.modules.assistant.infrastructure.config import LLMConfig, PipelineConfig, load_config
from geoint.modules.assistant.infrastructure.llm import build_llm_client
from geoint.modules.assistant.application.pipeline import SatelliteAnalyticsPipeline

logger = logging.getLogger(__name__)

VALID_FLOWS = ("live", "analytics", "unknown")
# Hybrid mode only -- adds "general" (Flow 3) and "greeting" (a canned welcome,
# no LLM call needed) to the classifier's choices.
HYBRID_VALID_FLOWS = ("live", "analytics", "general", "greeting", "unknown")

# Hybrid mode only: the canned reply for flow="greeting" (small talk / "what
# can you do" -- not an actual question). Deterministic, not an LLM call --
# a hello doesn't need Flow 3's reasoning, and this is instant either way.
GEOINT_WELCOME_MESSAGE = (
    "Hi there! \U0001f44b I'm GeoInt, your assistant for land-change analysis, "
    "regional trends, and general questions too. What would you like to explore?"
)

DISPATCH_SYSTEM_PROMPT = """You are a router for a satellite change-detection system. \
Decide which of two engines should handle the user's question and call \
`route_query` exactly once. Never answer in plain text.

- flow="live": the user wants change detection RUN NOW, producing a FRESH
  before/after comparison plus imagery -- "recent" change, "last N months/days"
  (a relative window), or between TWO explicit dates. Examples: "what is the
  recent area change in Khurnak 1", "how much area changed in Amo Chu in the
  last 6 months", "area change between 2020-10-06 and 2020-10-28 for Dramana".
  These name ONE region and ONE time window spanning two different points in
  time, and expect a fresh comparison to be computed now.

- flow="analytics": the user asks a QUESTION ABOUT ALREADY-STORED results --
  rankings, totals, trends, comparisons between years or named regions, no-change lists,
  cloud/snow coverage, OR a lookup of the already-detected change for ONE region
  on ONE specific calendar day (not a range, not "recent", not "last N
  days/months" -- just one named date). Examples: "which region has the most
  change", "top 5 regions with more than 0.1 km2 change", "total change in 2022",
  "which year had the highest change", "compare change between 2021 and 2025",
  "which regions had no change in 2021", "show Wujiang's trend from 2020 to 2026",
  "which region has more cloud coverage", "what is the area change identified in
  Rudok Camp 1 on 5-7-2026", "how much change was detected in Amo Chu on
  2021-01-11". A single specific date names an event that was already computed
  and stored -- it is a lookup, not a fresh run, even though it names only one
  region.

- flow="unknown": doesn't fit either.

Rule of thumb: a relative window ("recent"/"last N days") or TWO explicit dates
=> live. A single specific date, ranking, totals, multi-year, multi-region,
no-change, or coverage => analytics.
Output only the tool call."""

# Appended to DISPATCH_SYSTEM_PROMPT only when mode="hybrid" -- never seen by
# the classifier in default mode, so it cannot change existing routing.
HYBRID_DISPATCH_EXTRA_PROMPT = """

- flow="general": anything answerable from general knowledge or reasoning alone
  -- definitions, unit conversions, explaining a term (e.g. "what does NDVI
  mean"), simple calculations, remote-sensing/geospatial background -- that
  names no region+time and isn't asking about stored analytics. Examples:
  "what does NDVI mean", "convert 50 acres to square km", "what is Sentinel-2's
  revisit time", "explain what a false-color composite is".

- flow="greeting": small talk with no real question -- a bare hello, thanks,
  or "what can you do" -- not a request for change detection, analytics, or a
  general-knowledge answer. Examples: "hi", "hii", "hello", "hey there",
  "thanks", "what can you do".

Updated rule of thumb: a relative window ("recent"/"last N days") or TWO
explicit dates => live. A single specific date, ranking, totals, multi-year,
multi-region, no-change, or coverage => analytics. A general-knowledge /
definition / conversion / explanation question with no region+time and no
stored-data lookup => general. A bare greeting/small talk with no real
question => greeting."""


def _build_dispatch_agent(llm_config: LLMConfig, hybrid: bool = False):
    valid_flows = HYBRID_VALID_FLOWS if hybrid else VALID_FLOWS
    prompt_text = DISPATCH_SYSTEM_PROMPT + (HYBRID_DISPATCH_EXTRA_PROMPT if hybrid else "")

    def route_query(flow: str = "unknown"):
        return {"flow": flow}
    tool = Tool(
        name="route_query",
        description=f"Record which engine handles the query: {', '.join(repr(f) for f in valid_flows)}.",
        parameters=[ToolParameter(name="flow", type="string", required=True,
                                  description=f"One of: {', '.join(valid_flows)}.",
                                  enum=list(valid_flows))],
        tool_type=ToolType.CUSTOM, function=route_query,
        required_permission="basic", trust_level="trusted",
    )
    tools = ToolProcessor(); tools.add_tool(tool)
    # Routing is a classification, not generation -- temperature=0 (not the shared
    # LLM_TEMPERATURE prose knob) so the same question always routes the same way.
    return create_agent(
        name="DispatchAgent",
        system_prompt=SystemPrompt("DispatchAgent", prompt_text),
        llm_client=build_llm_client(llm_config, temperature=0.0),
        tools_processor=tools,
        config=AgentConfig(temperature=0.0, max_iter=3,
                           verbose=False, auto_save_chat_history=False),
    )


class DispatcherError(RuntimeError):
    pass


_ISO_DATE_RE = re.compile(r"(?<!\d)20\d{2}-\d{1,2}-\d{1,2}(?!\d)")


def _deterministic_flow_hint(user_query: str) -> Optional[str]:
    """Guard the two routing decisions that are unambiguous from the text.

    The dispatcher model is still used for natural-language questions, but a
    literal date must not be allowed to drift into the live engine (or the live
    engine's two-date contract).  This also makes the report's single-date
    live-observation queries deterministic when the model is busy or uncertain.
    """
    text = str(user_query or "").lower()
    dates = _ISO_DATE_RE.findall(text)
    from geoint.modules.assistant.domain.temporal import relative_period_reading
    relative = bool(re.search(r"\b(recent|latest|between)\b", text)) or relative_period_reading(text) is not None
    if len(dates) >= 2 or (relative and len(dates) >= 1):
        return "live"
    if len(dates) == 1 and not relative:
        return "analytics"
    return None


ENGINE = os.environ.get("ASSISTANT_ENGINE", "agent").strip().lower()


class UnifiedPipeline:
    """One entrypoint over both flows. Flow 1 (live_pipeline) is imported lazily so
    this package can still start up even if Flow 1's dependencies aren't available."""

    def __init__(self, config: Optional[PipelineConfig] = None, live_config: Any = None,
                 engine: Optional[str] = None):
        self.config = config or load_config()
        self.analytics = SatelliteAnalyticsPipeline(config=self.config)
        self._live = None
        self._live_config = live_config
        self._general = None
        self.engine = (engine or ENGINE)
        self._agent = None
        if self.engine == "agent":
            # Build the analytics snapshot in the background so the first
            # question doesn't pay for it.
            import threading
            from geoint.modules.assistant.domain.semantic_layer import get_snapshot_manager
            threading.Thread(target=self._warm, args=(get_snapshot_manager(self.config.db),),
                             name="assistant-snapshot-warm", daemon=True).start()

    @staticmethod
    def _warm(manager) -> None:
        try:
            manager.get()
        except Exception:
            logger.warning("Analytics snapshot warm-up failed; it will be built on first use", exc_info=True)

    def _get_agent(self):
        if self._agent is None:
            from geoint.modules.assistant.application.agent import GeoIntAgent
            self._agent = GeoIntAgent(config=self.config, live_pipeline_factory=self._get_live)
        return self._agent

    def _get_live(self):
        if self._live is None:
            try:
                from geoint.modules.assistant.application.live_pipeline import SatelliteChangeRAGPipeline  # Flow 1
            except Exception as exc:  # pragma: no cover
                raise DispatcherError(
                    "Live (Flow 1) pipeline is not importable (assistant.live_pipeline)."
                ) from exc
            self._live = SatelliteChangeRAGPipeline(config=self._live_config)
        return self._live

    def _get_general(self):
        # Lazily imported like _get_live, and for the same reason: a hybrid-
        # mode-only dependency shouldn't block startup for callers who never
        # use it. Unlike Flow 1, Flow 3 has no extra dependencies of its own
        # (same yukta/LLM client as every other flow) -- this is really just
        # "build once" rather than "import defensively".
        if self._general is None:
            from geoint.modules.assistant.application.general import GeneralPipeline  # Flow 3 (hybrid mode only)
            self._general = GeneralPipeline(config=self.config)
        return self._general

    @staticmethod
    def _extract_flow(run_result: Dict[str, Any]) -> str:
        for call in reversed(run_result.get("tool_calls") or []):
            if call.get("tool") == "route_query":
                res = call["result"]
                if res.get("success"):
                    return (res["result"].get("flow") or "unknown").strip()
        return "unknown"

    def run(self, user_query: str, on_progress: Optional[Callable[[str], None]] = None,
            mode: str = "hybrid", on_token: Optional[Callable[[Optional[str]], None]] = None,
            history: Optional[list] = None) -> Dict[str, Any]:
        from geoint.modules.assistant.domain.guardrails import blocked_task_reply
        from geoint.modules.assistant.application.scoped_data import out_of_scope_reply

        task_refusal = blocked_task_reply(user_query)           # code and other hard tasks: refused before any model call
        if task_refusal is not None:
            return {"flow": "general", "answer": task_refusal, "intent": {"engine": "task-guard", "refused": True}, "rows": None, "sql": None}
        refusal = out_of_scope_reply(user_query)                # region-limited accounts: never touch another sector
        if refusal is not None:
            return {"flow": "general", "answer": refusal, "intent": {"engine": "scope-guard", "refused": True}, "rows": None, "sql": None}
        if self.engine == "agent":
            from geoint.modules.assistant.application.agent import AgentError
            try:
                return self._get_agent().run(user_query, on_progress=on_progress, on_token=on_token,
                                             history=history, mode=mode)
            except AgentError as exc:
                logger.error("Agent engine failed (%s); falling back to legacy pipeline", exc)
            except Exception:
                logger.exception("Agent engine crashed; falling back to legacy pipeline")
            if on_token is not None:
                on_token(None)  # discard any partial streamed draft
            if on_progress:
                on_progress("Retrying with the fallback engine...")
        return self._run_legacy(user_query, on_progress=on_progress, mode=mode)

    def _run_legacy(self, user_query: str, on_progress: Optional[Callable[[str], None]] = None,
                    mode: str = "hybrid") -> Dict[str, Any]:
        def progress(msg: str) -> None:
            if on_progress: on_progress(msg)

        # "change_detection" (the default) reproduces the pre-existing behavior
        # exactly -- same prompt, same allowed flows. "hybrid" is the only mode
        # that ever offers Flow 3.
        hybrid = mode == "hybrid"

        progress("Deciding how to handle the question...")
        # A fresh agent per call -- Agent.messages is a shared mutable list with
        # no locking, so reusing one instance across concurrent requests (this API
        # serves them on background threads) can interleave/corrupt conversations
        # between requests even with reset_conversation=True.
        dispatch_agent = _build_dispatch_agent(self.config.llm, hybrid=hybrid)
        try:
            dispatch = dispatch_agent.run(user_message=user_query, reset_conversation=True)
        except Exception as exc:
            logger.exception("Dispatch agent failed for %r", user_query)
            raise DispatcherError(f"Could not route the query: {exc}") from exc
        flow = _deterministic_flow_hint(user_query) or self._extract_flow(dispatch)
        logger.info("Dispatch: %r -> flow=%s (mode=%s)", user_query, flow, mode)

        if flow == "live":
            result = self._get_live().run(user_query, on_progress=on_progress)
            result["flow"] = "live"
            return result
        if flow == "analytics":
            result = self.analytics.run(user_query, on_progress=on_progress)
            result["flow"] = "analytics"
            return result
        if flow == "general" and hybrid:
            try:
                result = self._get_general().run(user_query, on_progress=on_progress)
            except Exception as exc:
                logger.exception("General-knowledge flow failed for %r", user_query)
                raise DispatcherError(f"Could not answer the question: {exc}") from exc
            result["flow"] = "general"
            return result
        if flow == "greeting" and hybrid:
            # Deterministic canned reply -- no LLM call, no DB lookup needed
            # for "hi"/"thanks"/"what can you do".
            return {"flow": "greeting", "answer": GEOINT_WELCOME_MESSAGE}
        return {
            "flow": "unknown",
            "answer": (
                "I couldn't tell whether you want a live change-detection run for one "
                "region and time window, or an analytics question over stored results. "
                "Could you rephrase? For live: name one region and a period (e.g. 'recent "
                "change in Khurnak 1'). For analytics: ask a ranking/total/trend/comparison "
                "(e.g. 'top 5 regions by change in 2025')."
                if not hybrid else
                "I couldn’t tell how to handle that question. For live change detection: "
                "name a region and a period (e.g. “recent change in Khurnak 1”). For "
                "analytics: ask for a ranking, total, trend, or comparison (e.g. “top 5 "
                "regions by change in 2025”). Or just ask a general question (e.g. “what "
                "does NDVI mean”). Try rephrasing your question and I’ll do my best to help."
            ),
        }


def run_unified(user_query: str, config: Optional[PipelineConfig] = None,
                on_progress: Optional[Callable[[str], None]] = None,
                mode: str = "hybrid") -> Dict[str, Any]:
    return UnifiedPipeline(config=config).run(user_query, on_progress=on_progress, mode=mode)
