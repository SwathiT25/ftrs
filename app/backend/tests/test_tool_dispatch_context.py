"""Tests that `dispatch_tool_calls` propagates ContextVars into its worker threads.

The per-query date scope (`retrieval/query_scope.py`) is a ContextVar set once in the
request thread by `scout.run_scout`, and read by SQL-building code that runs inside
the tool-dispatch thread pool. ContextVars do not cross a `ThreadPoolExecutor`
boundary on their own, so without explicit propagation every date filter silently
reverts to its `None` default and filters nothing -- while still returning a
confident, well-formed answer.

`test_query_scope.py` cannot catch that class of bug: it calls `sql_filter` in the
same thread that set the range, which passes whether propagation works or not. The
tests here deliberately assert from INSIDE a worker.

THE BARRIER IS THE POINT OF THIS FILE. It forces the dispatched calls to genuinely
overlap, which is the only thing that distinguishes the correct fix (one
`contextvars.copy_context()` per task, taken in the calling thread) from the
shortcut that looks identical under a fast test: a single shared Context reused by
every worker. `Context.run()` raises "cannot enter context: ... is already entered"
when the same Context is entered concurrently from another thread, so the shared
variant passes whenever the tasks happen not to overlap and fails under exactly the
concurrent load this dispatcher exists to create.
"""

from __future__ import annotations

import threading

import pytest

from app.agents.tool_dispatch import dispatch_tool_calls
from app.models.platforms import PLATFORMS
from app.retrieval import query_scope

# Long enough to be nowhere near a real overlap window, short enough that a broken
# propagation path fails the test instead of hanging the suite.
BARRIER_TIMEOUT = 5.0

START = "2026-01-01"
END = "2026-01-31"

# A platform whose timestamp is trusted for hard filtering. reddit is deliberately
# exempt (timestamp_is_estimated), so it would return ("", []) regardless and prove
# nothing here.
SPEC = PLATFORMS["twitter_posts"]


@pytest.fixture(autouse=True)
def _reset_scope():
    """The scope is a ContextVar, so it leaks between tests unless cleared."""
    query_scope.set_date_range(None, None)
    yield
    query_scope.set_date_range(None, None)


class _FakeAgent:
    """Minimal stand-in for a yukta Agent -- only what `_dispatch_one` touches.

    `execute_tool` runs in a worker thread, so whatever `probe` returns is the
    answer to "what did the worker actually see?".
    """

    use_memory_cache = False
    chat = None
    agent_name = "fake-agent"

    def __init__(self, probe, barrier=None):
        self._probe = probe
        self._barrier = barrier
        self.observed: list = []
        self.calls: list[str] = []

    def execute_tool(self, tool_name, tool_args):
        if self._barrier is not None:
            self._barrier.wait(timeout=BARRIER_TIMEOUT)
        self.calls.append(tool_name)
        self.observed.append(self._probe())
        return {"success": True, "result": {"evidence": []}}


def _call(i: int) -> dict:
    """A tool call shaped the way the LLM client hands them over.

    `arguments` is a dict rather than a JSON string so the test does not depend on
    yukta's argument parser.
    """
    return {
        "id": f"call_{i}",
        "function": {"name": f"search_platform_{i}",
                     "arguments": {"semantic_query": f"query {i}"}},
    }


class TestScopeCrossesTheThreadBoundary:
    def test_every_concurrent_worker_sees_the_date_range(self):
        """4 calls forced to overlap must all observe the caller's range.

        This is the regression test for the propagation bug: before the fix every
        entry here was (None, None).
        """
        n = 4
        agent = _FakeAgent(probe=query_scope.get_date_range,
                           barrier=threading.Barrier(n))
        query_scope.set_date_range(START, END)

        dispatch_tool_calls(agent, [_call(i) for i in range(n)], max_workers=n)

        assert agent.observed == [(START, END)] * n

    def test_sql_filter_emits_the_date_predicate_inside_a_worker(self):
        """Ties the assertion to the real consumer, not just the plumbing.

        `sql_filter` is what actually turns the scope into SQL, so exercising it
        from inside the pool is the closest an offline test gets to proving a date
        window reaches Postgres.
        """
        n = 3
        agent = _FakeAgent(probe=lambda: query_scope.sql_filter(SPEC),
                           barrier=threading.Barrier(n))
        query_scope.set_date_range(START, END)

        dispatch_tool_calls(agent, [_call(i) for i in range(n)], max_workers=n)

        assert len(agent.observed) == n
        for sql, params in agent.observed:
            assert f"{SPEC.timestamp_col} >= %s" in sql
            # The staged end-date fix: inclusive of the whole final day, not
            # truncated to its midnight.
            assert f"{SPEC.timestamp_col} < %s::date + interval '1 day'" in sql
            assert params == [START, END]

    def test_no_scope_set_still_dispatches_cleanly(self):
        """An unset scope must propagate as an unset scope, not blow up."""
        agent = _FakeAgent(probe=query_scope.get_date_range)

        dispatch_tool_calls(agent, [_call(0)], max_workers=1)

        assert agent.observed == [(None, None)]
        assert query_scope.sql_filter(SPEC) == ("", [])


class TestWorkerIsolation:
    def test_a_worker_writing_the_scope_does_not_leak_back_to_the_caller(self):
        """Each task runs in its own Context copy, so writes stay in the worker.

        This is what makes the propagation safe to add: concurrent requests in
        different threads still cannot contaminate each other's scope, which is the
        whole reason query_scope.py uses a ContextVar over a module global.
        """
        query_scope.set_date_range(START, END)

        def _overwrite_from_inside_the_worker():
            query_scope.set_date_range("1999-01-01", "1999-12-31")
            return query_scope.get_date_range()

        agent = _FakeAgent(probe=_overwrite_from_inside_the_worker)
        dispatch_tool_calls(agent, [_call(0)], max_workers=1)

        assert agent.observed == [("1999-01-01", "1999-12-31")]
        assert query_scope.get_date_range() == (START, END)


class TestDispatchContract:
    def test_results_stay_in_input_order_under_concurrency(self):
        """Callers build conversation messages from this order, so it must hold
        even though the calls run concurrently."""
        n = 4
        agent = _FakeAgent(probe=query_scope.get_date_range,
                           barrier=threading.Barrier(n))
        calls = [_call(i) for i in range(n)]

        dispatched = dispatch_tool_calls(agent, calls, max_workers=n)

        assert [d["tool"] for d in dispatched] == [f"search_platform_{i}" for i in range(n)]
        assert [d["arguments"]["semantic_query"] for d in dispatched] == [
            f"query {i}" for i in range(n)
        ]

    def test_no_tool_calls_is_a_no_op(self):
        agent = _FakeAgent(probe=query_scope.get_date_range)
        assert dispatch_tool_calls(agent, []) == []
        assert agent.calls == []
