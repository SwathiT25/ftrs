"""Shared chat-completion LLM client factory for the agent stages.

Two tiers:

* `make_llm_client()` - the main model, used by Synthesis and Verifier, which do
  open-ended generation over a large evidence pack.
* `make_fast_llm_client()` - the deleted Researcher and Planner stages. Neither generates prose:
  the Researcher reformulates a question into <=3 subqueries, the Planner
  classifies and picks tool names from a fixed catalog. Those are low-reasoning
  structured-output tasks that a smaller/faster model handles at a fraction of the
  latency, and they sit on the critical path before any retrieval starts.

The fast tier falls back to the main model when `FAST_LLM_MODEL` /
`FAST_LLM_BASE_URL` are unset, so the split is opt-in and a single configured
endpoint still runs the whole pipeline.

Kept as factories (not singletons) so agents hold independent conversation state
rather than sharing one client's internal session cache.
"""
import logging

from yukta.core.Clients.vllm_client import VLLMClient

from social_media_service.modules.social.application.config import LLM

logger = logging.getLogger(__name__)

_fast_tier_logged = False


def make_llm_client(max_tokens: int = 4096) -> VLLMClient:
    """`max_tokens` must be set explicitly - if left unset, this vLLM server
    defaults to requesting output up to the full remaining context window,
    which reliably blows past max_model_len once there's any real prompt.
    """
    base_url, model = LLM.require()
    return VLLMClient(model, base_url=base_url, max_tokens=max_tokens)


def make_fast_llm_client(max_tokens: int = 1024) -> VLLMClient:
    """Client for the Researcher/Planner tier. Falls back to the main model."""
    global _fast_tier_logged
    base_url, model = LLM.require_fast()
    if not _fast_tier_logged:
        if LLM.has_distinct_fast_model():
            logger.info("fast agent tier -> %s at %s", model, base_url)
        else:
            logger.info(
                "FAST_LLM_MODEL not set - Researcher/Planner share the main model (%s). "
                "Setting a smaller model here is the main latency lever on the "
                "pre-retrieval path.", model,
            )
        _fast_tier_logged = True
    return VLLMClient(model, base_url=base_url, max_tokens=max_tokens)
