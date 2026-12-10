"""Optional raw-model-output logging for debugging strict-contract validation failures.

``rag_pipeline_updated``'s strict parsers (planner, India router, reasoning,
specialists) deliberately never expose the raw untrusted model JSON in an API
response -- only a clean validation error message (e.g. "lens_allocation[0].
relevance_level: must be null for every non-India lens"). That's the right
behavior for callers, but it means diagnosing *why* a specific deployment's
model keeps violating the schema requires seeing the actual raw output, which
this module captures to the server log -- and only the server log, never the
HTTP response -- when explicitly enabled.

Enabled only via ``RAG_DEBUG_RAW_MODEL_OUTPUT=true`` (off by default): raw
model output can be large and may echo back retrieved article text, so this
is a deliberate opt-in debugging aid, not a production log stream.

Implemented as a monkeypatch of ``QueryPlanner._bind_and_parse`` applied from
here, not an edit to ``rag_pipeline_updated``'s own source -- consistent with
how ``yukta_bootstrap.py`` patches factory classes rather than the pipeline
package itself.
"""

from __future__ import annotations

import functools
import logging
import os

logger = logging.getLogger("backend.debug_raw_output")

_installed = False


def _enabled() -> bool:
    return os.environ.get("RAG_DEBUG_RAW_MODEL_OUTPUT", "").strip().casefold() in {
        "1", "true", "yes", "on",
    }


def install_if_enabled() -> None:
    """Patch QueryPlanner to log raw planner JSON when validation rejects it.

    Idempotent and a no-op unless RAG_DEBUG_RAW_MODEL_OUTPUT is set. Must run
    before the first pipeline build (see main.py) since it patches the class
    used by every QueryPlanner instance, not a specific instance.
    """
    global _installed
    if _installed or not _enabled():
        return

    from rag_pipeline_updated import planner as planner_module

    # Class-level access on a @staticmethod already yields the plain
    # function (no .__func__ unwrap needed/available here).
    original_bind_and_parse = planner_module.QueryPlanner._bind_and_parse

    @staticmethod
    @functools.wraps(original_bind_and_parse)
    def _bind_and_parse_with_logging(raw_plan, *, original_query, as_of, india_assessment):
        try:
            return original_bind_and_parse(
                raw_plan, original_query=original_query, as_of=as_of, india_assessment=india_assessment
            )
        except Exception as exc:
            logger.warning(
                "planner output failed validation (%s: %s); raw output follows:\n%s",
                type(exc).__name__, exc, raw_plan,
            )
            raise

    planner_module.QueryPlanner._bind_and_parse = _bind_and_parse_with_logging
    logger.info("RAG_DEBUG_RAW_MODEL_OUTPUT enabled: raw planner output will be logged on validation failure")
    _installed = True
