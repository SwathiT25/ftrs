"""
lifecycle.py — Agent runtime lifecycle states.

Defined here (yukta.core) rather than yukta.api.models to avoid
the circular import that would arise from agent.py importing api.models
while api.transformer imports Agent from yukta.
"""

from enum import Enum


class AgentLifecycleState(str, Enum):
    """
    Precise runtime state of an agent during execution.

    Transitions:
        IDLE         → PROCESSING    (run() called)
        PROCESSING   → WAITING_TOOL  (tool call issued by LLM)
        WAITING_TOOL → PROCESSING    (tool result received, next LLM call)
        PROCESSING   → DONE          (run completed successfully)
        PROCESSING   → FAILED        (unrecoverable error or max_iter reached)
        WAITING_TOOL → FAILED        (tool error that aborts run)
        any          → CANCELLED     (external cancellation signal)
    """
    IDLE = "idle"
    PROCESSING = "processing"
    WAITING_TOOL = "waiting_tool"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"
