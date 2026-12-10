"""The chatbot trace helpers must never change an answer: they pass results and errors through untouched."""
import pytest

from geoint.modules.assistant.infrastructure.tracing import traced_run, traced_tool


class _Pipe:
    def run(self, query, **kw):
        if query == "boom":
            raise ValueError("boom")
        return {"answer": f"echo {query}", "flow": "general", "kw": kw}


def test_traced_run_returns_the_pipeline_result():
    out = traced_run(_Pipe(), "hello", mode="hybrid", history=None)
    assert out["answer"] == "echo hello" and out["kw"]["mode"] == "hybrid"


def test_traced_run_reraises_errors():
    with pytest.raises(ValueError):
        traced_run(_Pipe(), "boom")


def test_traced_tool_passes_result_and_error():
    ok = traced_tool("t", lambda a, s, n, p: {"x": a["v"]})
    assert ok({"v": 1}, None, None, None) == {"x": 1}
    bad = traced_tool("t", lambda a, s, n, p: (_ for _ in ()).throw(RuntimeError("no")))
    with pytest.raises(RuntimeError):
        bad({}, None, None, None)
