"""Runs one Yukta agent turn with its tool calls dispatched concurrently.

`Agent.run()` (yukta 2.1.0, installed package - not vendored in this repo) already
does exactly the shape every agent here wants at `max_iter=1`: one LLM completion,
then whatever tool calls that completion contains, then stop before a second,
text-producing turn (confirmed by reading `agent.py`'s loop directly - the iteration
counter increments *before* the `max_iter` check, so iteration 2 always returns early
once iteration 1 executed any tool calls). `AgentConfig.enable_parallel_tools` and
`parallel_tool_workers` exist on the config object but are never read anywhere in
`agent.py` - dead config, not a working toggle. The one thing actually wrong with
`Agent.run()` for this codebase's purposes is that it executes the turn's tool calls
in a plain sequential `for` loop.

This module reproduces that one round itself, calling the same public/semi-public
`Agent` methods `Agent.run()` calls internally (`_initialize_conversation()`,
`get_system_prompt()`, `execute_tool()`, `llm_client.generate()`), so it tracks
`agent.py` rather than re-deriving its behaviour - but dispatches the resulting tool
calls through a `ThreadPoolExecutor` instead of one at a time.

Split into two primitives (`get_turn_completion`, `dispatch_tool_calls`) rather than
one combined call, because `scout.py` needs to inspect and filter the completion's
raw tool calls - drop out-of-scope searches, cap the block count, split out the
`begin` call - *before* any of them execute. `run_single_turn_concurrent` below is
the no-filtering convenience wrapper for callers that don't need that.

`execute_tool()` is safe to call concurrently on one `Agent` instance: the tool
functions themselves are stateless closures over the retrieval chain (see
`tools/platform_tools.py`'s module docstring), and the only shared mutable state it
touches is `agent.stats[...] += 1` counters - imprecise under a race, not corrupted
by one, and not read on any decision path in this codebase.

CONTEXTVARS ARE PROPAGATED into the worker threads (see `dispatch_tool_calls`).
Dispatching a turn's tool calls off the request thread is exactly the boundary a
`ContextVar` does NOT cross by itself, and two things downstream of here depend on
crossing it: `retrieval/query_scope.py`'s per-query date scope (read by
`keyword_search.py`, `retrieval/evidence.py` and `tools/author_tools.py`) and the
OTel span context `answer_query()` opens. Without propagation both silently read
their defaults - an empty date scope that filters nothing, and tool spans that
appear as disconnected trace roots instead of nesting under the request.

SCOPE: only supports the "legacy messages-list" conversation mode - no `Chat`, no
`Memory`. That's what every agent in this codebase actually runs in (every
`AgentConfig` here sets `auto_save_chat_history=False` and never passes `memory=`),
enforced by `_require_legacy_mode()` below rather than assumed silently.

NOT reimplemented: `Agent.run()`'s max-tokens continuation/retry loop (triggered by
`response.is_incomplete()`). Every caller here sizes `max_tokens` specifically to
avoid truncation, so this should be rare; if it happens anyway, callers see it via
the `incomplete` flag rather than a silently dropped tail.
"""
import contextvars
import logging
from concurrent.futures import ThreadPoolExecutor

from yukta.core.Clients.llmclientfactory import format_tools_for_api, parse_tool_call_arguments

logger = logging.getLogger(__name__)

DEFAULT_MAX_WORKERS = 4


def _require_legacy_mode(agent) -> None:
    if agent.use_memory_cache or agent.chat is not None:
        raise ValueError(
            f"tool_dispatch only supports yukta's legacy messages-list mode "
            f"(use_memory_cache=False, chat=None); agent '{agent.agent_name}' has "
            f"use_memory_cache={agent.use_memory_cache}, chat={agent.chat is not None!r}. "
            f"Every agent built by this codebase's create_agent() calls sets "
            f"auto_save_chat_history=False and passes no memory=, which is what makes "
            f"the legacy path active - if that changed, this function needs updating too."
        )


def get_turn_completion(agent, user_message: str, tool_names: list[str] | None = None):
    """Runs exactly one LLM completion for `agent` - the first half of what
    `Agent.run(reset_conversation=True)` would do at `max_iter=1`, stopping short
    of executing any tool calls the completion contains.

    `tool_names` restricts which of the agent's registered tools are ADVERTISED to
    the model, without unregistering them - they stay resolvable by
    `execute_tool()`, which is what lets `scout.py` offer only `begin` while still
    dispatching the search tools its plan names. `None` advertises everything.

    Returns `(response, incomplete)`. Does NOT touch `agent.messages` beyond
    resetting + seeding it with the system + user message (no assistant/tool
    messages are appended) - callers that dispatch the resulting tool calls and
    want normal conversation bookkeeping do that themselves (see
    `run_single_turn_concurrent`); one-shot callers that never make a second LLM
    call from this `agent` (e.g. `scout.py`) don't need to.
    """
    _require_legacy_mode(agent)

    agent.messages = []
    agent._initialize_conversation()
    agent.messages.append({"role": "user", "content": user_message})

    tools = format_tools_for_api(agent.tools_processor.format_for_llm(tool_names))
    response = agent.llm_client.generate(messages=agent.messages, tools=tools if tools else None)

    agent.stats["llm_calls"] += 1
    agent.stats["total_tokens"] += response.usage.get("total_tokens", 0)
    if response.has_cache_hit():
        agent.stats["cache_hits"] += 1
        agent.stats["total_cached_tokens"] += response.get_cache_info().get("cached_tokens", 0)
    else:
        agent.stats["cache_misses"] += 1

    incomplete = bool(response.is_incomplete())
    if incomplete:
        logger.warning(
            "[%s] response truncated (finish_reason=%r) - the max-tokens continuation "
            "retry Agent.run() would normally do is NOT implemented here; any tool "
            "calls in the completion still execute against whatever the model emitted.",
            agent.agent_name, response.finish_reason,
        )
    return response, incomplete


def _dispatch_one(agent, tool_call: dict) -> dict:
    tool_name = (tool_call.get("function") or {}).get("name")
    raw_args = (tool_call.get("function") or {}).get("arguments", "{}")
    try:
        tool_args = raw_args if isinstance(raw_args, dict) else parse_tool_call_arguments(raw_args)
    except Exception as e:  # noqa: BLE001 - malformed args must not crash the whole turn
        logger.warning("failed to parse arguments for tool %s: %s", tool_name, e)
        tool_args = {}
    result = agent.execute_tool(tool_name, tool_args)
    return {"tool_call": tool_call, "tool": tool_name, "arguments": tool_args, "result": result}


def dispatch_tool_calls(agent, tool_calls: list[dict], max_workers: int = DEFAULT_MAX_WORKERS) -> list[dict]:
    """Concurrently executes `tool_calls` (already filtered/capped by the caller)
    via `agent.execute_tool()`. Returns one dict per call, `{"tool", "arguments",
    "result", "tool_call"}`, in the SAME order as the input list - `.map` preserves
    input order in its output even though the underlying calls run concurrently,
    and callers that build conversation messages from this need that order to
    match what the model actually issued.
    """
    if not tool_calls:
        return []
    workers = min(max_workers, len(tool_calls))

    # ONE Context COPY PER TASK, TAKEN HERE IN THE CALLING THREAD. Both halves of
    # that are load-bearing and the obvious simplification of either one is broken:
    #
    #   - Taken *here*, not inside the worker: `copy_context()` called from a worker
    #     copies that worker's own (empty) context, which is the bug this exists to
    #     fix, not the fix.
    #   - One *per task*, not one shared copy: `Context.run()` raises
    #     "RuntimeError: cannot enter context: <Context ...> is already entered" when
    #     the same Context object is entered concurrently from another thread. A
    #     single shared copy therefore PASSES a fast unit test - the tasks finish
    #     before they ever overlap - and then raises under precisely the concurrent
    #     load this module exists to create. That trade (silently-wrong results for
    #     an intermittent crash under load) is strictly worse than the original bug,
    #     so this must not be "simplified" back to a shared context.
    #
    # `test_tool_dispatch_context.py` pins both properties down with a Barrier that
    # forces the calls to genuinely overlap.
    jobs = [(contextvars.copy_context(), tc) for tc in tool_calls]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(lambda job: job[0].run(_dispatch_one, agent, job[1]), jobs))


def run_single_turn_concurrent(agent, user_message: str,
                                max_workers: int = DEFAULT_MAX_WORKERS) -> dict:
    """No-filtering convenience wrapper: `get_turn_completion` + `dispatch_tool_calls`
    with full conversation bookkeeping, for callers with no tool-call filtering logic
    of their own.

    Returns the same shape `Agent.run()` returns in both of its terminal cases:
    - tool calls were made: `{"success": False, "tool_calls": [...], ...}` (matches
      `Agent.run()` stopping at the max_iter=1 boundary before a text-producing turn)
    - no tool calls: `{"success": True, "tool_calls": [], "content": "..."}`
    """
    response, incomplete = get_turn_completion(agent, user_message)

    if not response.has_tool_calls():
        agent.messages.append({"role": "assistant", "content": response.content or ""})
        return {"success": True, "tool_calls": [], "content": response.content or "",
                "incomplete": incomplete}

    agent.messages.append({
        "role": "assistant",
        "content": response.content or "",
        "tool_calls": response.tool_calls,
    })

    dispatched = dispatch_tool_calls(agent, response.tool_calls, max_workers=max_workers)

    tool_calls_made = []
    for d in dispatched:
        tool_calls_made.append({"tool": d["tool"], "arguments": d["arguments"], "result": d["result"]})
        agent.messages.append({
            "role": "tool",
            "tool_call_id": d["tool_call"].get("id", ""),
            "name": d["tool"],
            "content": agent._format_tool_result(d["result"]),
        })

    return {"success": False, "tool_calls": tool_calls_made, "content": response.content or "",
            "incomplete": incomplete}
