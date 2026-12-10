"""GeoInt assistant: natural-language access to change detection and analytics.

Default engine (ASSISTANT_ENGINE=agent) -- agent.py: one tool-calling LLM loop
over deterministic tools. The LLM interprets (dates, names, SQL over curated
tables); code decides (location resolution, date snapping, guarded SQL on an
isolated snapshot, the change-detection service), and every number in the
answer is checked against tool results.

  agent.py           unified agent, tools, number guard, token streaming
  semantic_layer.py  curated analytics tables in a locked-down in-memory DuckDB
  sql_guard.py       AST validation + timeout/row-capped execution of LLM SQL
  temporal.py        date grounding, strict ISO parsing, cloud-gap expansion
  live_pipeline.py   change-detection execution + deterministic report

Legacy engine (ASSISTANT_ENGINE=legacy, and automatic fallback): dispatcher ->
extractor -> fixed SQL templates / live resolver -> summarizer.
"""
from geoint.modules.assistant.application.pipeline import PipelineError, SatelliteAnalyticsPipeline, run_pipeline
from geoint.modules.assistant.application.dispatcher import DispatcherError, UnifiedPipeline, run_unified

__all__ = [
    "SatelliteAnalyticsPipeline", "run_pipeline", "PipelineError",
    "UnifiedPipeline", "run_unified", "DispatcherError",
]
