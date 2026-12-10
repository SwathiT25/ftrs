"""Flow 3, hybrid-mode only: general-knowledge Q&A.

Definitions, unit conversions, remote-sensing/geospatial background, simple
calculations -- anything answerable from the model's own knowledge/reasoning
with no database lookup, no SQL, and no change-detection run. This is a plain
rephraser-free LLM answer (there is no deterministic fact object to preserve,
unlike Flow 1/2's summarizers), so accuracy here is only as good as the model's
own knowledge -- acceptable for this flow's scope (definitions/conversions/
explanations), never used for anything the change-detection database owns.

Only reachable when the caller passes mode="hybrid" to UnifiedPipeline.run
(see dispatcher.py) -- in the default "change_detection" mode the dispatcher
never offers this flow, so this module has zero effect on existing behavior.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Optional

from yukta import AgentConfig, SystemPrompt, create_agent

from geoint.modules.assistant.infrastructure.config import LLMConfig
from geoint.modules.assistant.infrastructure.llm import build_llm_client

GENERAL_SYSTEM_PROMPT = """You are a helpful general-knowledge assistant embedded \
alongside a satellite change-detection tool. Answer the user's question directly \
and concisely from your own knowledge and reasoning -- definitions, unit \
conversions, explanations of remote-sensing/geospatial terms, simple \
calculations, or general questions of any kind.

You have NO access to this system's change-detection database, imagery, or \
stored results. If the user is actually asking about a specific region's \
detected change, a ranking, or stored analytics, say so plainly and suggest \
they ask a region+date question instead (e.g. "recent change in <region>", or \
"top 5 regions by change in <year>") -- never guess or fabricate a figure that \
would need to come from that database.

Answer in plain prose (markdown allowed: lists, bold, code spans). Keep it \
focused and not overlong."""


def build_general_agent(llm_config: LLMConfig):
    llm_client = build_llm_client(llm_config)
    prompt = SystemPrompt("GeneralKnowledgeAgent", GENERAL_SYSTEM_PROMPT)
    return create_agent(
        name="GeneralKnowledgeAgent",
        system_prompt=prompt,
        llm_client=llm_client,
        config=AgentConfig(max_iter=1, verbose=False, auto_save_chat_history=False),
    )


class GeneralPipeline:
    """One-shot general-knowledge answerer. A fresh agent per call, matching
    every other agent in this package (see dispatcher.py's own comment) --
    Agent.messages is shared mutable state with no locking, and this API
    serves concurrent requests on background threads."""

    def __init__(self, config: Optional[Any] = None):
        # `config` is a PipelineConfig, matching the other flows' constructor
        # shape (see SatelliteAnalyticsPipeline) even though only `.llm` is used.
        self.config = config

    def run(self, user_query: str, on_progress: Optional[Callable[[str], None]] = None) -> Dict[str, Any]:
        if on_progress:
            on_progress("Answering from general knowledge...")
        agent = build_general_agent(self.config.llm)
        response = agent.invoke(user_query, use_llm=True)
        answer = response if isinstance(response, str) else response.get("response", "")
        return {"answer": answer.strip() if answer else "I don't have an answer for that."}
