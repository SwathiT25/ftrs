"""Cooperative cancellation of POST /api/summarizer/summarize."""

from __future__ import annotations

import asyncio
import threading
import time

import pytest
from fastapi import HTTPException

from summarizer_backend.routers import summarizer as router
from summarizer_backend.schemas.summarizer import SummarizeRequest
from summarizer_backend.services import summarizer_service as svc
from summarizer_backend.services.cancel import CancelToken, SummarizeCancelled, registry

USER = {"id": 7, "role": "user"}


class FakeBackend:
    def __init__(self, calls, on_search=None):
        self.calls = calls
        self.on_search = on_search

    def bm25_search(self, term, filters, size, prefilter_article_ids=None):
        self.calls.append(("bm25", term))
        if self.on_search:
            self.on_search(term)
        return []

    def vector_search(self, *a, **k):
        self.calls.append(("vector",))
        return []


@pytest.fixture
def calls(monkeypatch):
    rec: list = []
    monkeypatch.setattr(svc, "_get_backend", lambda: FakeBackend(rec))
    monkeypatch.setattr(svc, "_vector_search_enabled", lambda: False)
    monkeypatch.setattr(svc, "_date_scoped_article_ids", lambda a, b, **k: None)
    monkeypatch.setattr(svc, "_resolve_event_dates", lambda ids: {})
    monkeypatch.setattr(svc, "_resolve_mention_dates", lambda urls: {})
    monkeypatch.setattr(svc, "_resolve_event_times", lambda ids: {})
    monkeypatch.setattr(svc, "_resolve_mention_times", lambda urls: {})
    monkeypatch.setattr(svc, "_get_reranker", lambda: None)

    class LLM:
        def generate(self, messages):
            rec.append(("llm",))
            raise AssertionError("no articles, LLM must not run")

    monkeypatch.setattr(svc, "make_llm_client", lambda **k: LLM())
    return rec


def test_token_basics():
    t = CancelToken()
    t.raise_if_cancelled()
    t.cancel()
    assert t.cancelled
    with pytest.raises(SummarizeCancelled):
        t.raise_if_cancelled()


def test_cancel_none_runs_normally(calls):
    out = svc.search_and_summarize("a,b", "2026-01-01", "2026-01-02")  # cancel=None default
    assert out["count"] == 0
    assert [c for c in calls if c[0] == "bm25"] == [("bm25", "a"), ("bm25", "b")]


def test_token_stops_between_keywords(calls, monkeypatch):
    # Queries normally run in parallel (a cancel stops the ones not started yet); one worker
    # makes "b and c never start" deterministic.
    monkeypatch.setattr(svc, "_QUERY_WORKERS", 1)
    token = CancelToken()

    def cancel_after_first(term):
        if term == "a":
            token.cancel()

    monkeypatch.setattr(svc, "_get_backend", lambda: FakeBackend(calls, cancel_after_first))
    with pytest.raises(SummarizeCancelled):
        svc.search_and_summarize("a,b,c", "2026-01-01", "2026-01-02", cancel=token)
    assert calls == [("bm25", "a")]  # b and c never searched, no LLM


def test_precancelled_does_no_work(calls):
    token = CancelToken()
    token.cancel()
    with pytest.raises(SummarizeCancelled):
        svc.search_and_summarize("a", "2026-01-01", "2026-01-02", cancel=token)
    assert calls == []


def test_cancel_before_llm_not_swallowed(monkeypatch, calls):
    """A cancel arriving after retrieval must not become a fallback 'report'."""
    token = CancelToken()

    class Hit:
        doc_id = "d1"; score = 1.0; heading = "h"; chunk_text = "t"; sourceurl = "u"
        source_domain = "s"; source = {}; source_table = "x"; article_id = 1
        document_text = "t"

    monkeypatch.setattr(svc, "_resolve_hit_date", lambda *a: "2026-01-01")
    monkeypatch.setattr(svc, "_dedup_by_article", lambda hits, scores: hits)

    class B(FakeBackend):
        def bm25_search(self, *a, **k):
            super().bm25_search(*a, **k)
            return [Hit()]

    monkeypatch.setattr(svc, "_get_backend", lambda: B(calls))

    class LLM:
        def generate(self, messages):
            calls.append(("llm",))
            token.cancel()  # cancelled while the LLM call is in flight
            class R: content = "report"
            return R()

    monkeypatch.setattr(svc, "make_llm_client", lambda **k: LLM())
    with pytest.raises(SummarizeCancelled):
        svc.search_and_summarize("a", "2026-01-01", "2026-01-02", cancel=token)
    assert ("llm",) in calls


def _req(**kw):
    base = dict(keyword="a,b", date_from="2026-01-01", date_to="2026-01-02", request_id="req-12345678")
    base.update(kw)
    return SummarizeRequest(**base)


class FakeRequest:
    def __init__(self, disconnect_after=None):
        self.t0 = time.monotonic()
        self.after = disconnect_after

    async def is_disconnected(self):
        return self.after is not None and time.monotonic() - self.t0 >= self.after


def test_cancel_endpoint_404_unknown():
    with pytest.raises(HTTPException) as e:
        asyncio.run(router.post_summarize_cancel("nope-12345678", USER))
    assert e.value.status_code == 404


def test_cancel_endpoint_cancels_running_and_returns_409(monkeypatch):
    started = threading.Event()

    def fake(*a, cancel=None, **k):
        started.set()
        while True:
            cancel.raise_if_cancelled()
            time.sleep(0.01)

    monkeypatch.setattr(router.summarizer_service, "search_and_summarize", fake)

    async def go():
        run = asyncio.create_task(router.post_summarize(_req(), FakeRequest(), USER))
        while not started.is_set():
            await asyncio.sleep(0.01)
        # another user cannot cancel it
        with pytest.raises(HTTPException) as other:
            await router.post_summarize_cancel("req-12345678", {"id": 8})
        assert other.value.status_code == 404
        assert (await router.post_summarize_cancel("req-12345678", USER)) == {"cancelled": True}
        with pytest.raises(HTTPException) as e:
            await run
        return e.value

    exc = asyncio.run(go())
    assert exc.status_code == 409 and exc.detail == {"error": "summarize_cancelled"}
    assert "req-12345678" not in registry  # cleaned up
    with pytest.raises(HTTPException) as e:
        asyncio.run(router.post_summarize_cancel("req-12345678", USER))
    assert e.value.status_code == 404


def test_disconnect_cancels_and_returns_499(monkeypatch):
    seen = {}

    def fake(*a, cancel=None, **k):
        try:
            while True:
                cancel.raise_if_cancelled()
                time.sleep(0.01)
        finally:
            seen["stopped"] = True

    monkeypatch.setattr(router.summarizer_service, "search_and_summarize", fake)
    t0 = time.monotonic()
    with pytest.raises(HTTPException) as e:
        asyncio.run(router.post_summarize(_req(), FakeRequest(disconnect_after=0.2), USER))
    assert e.value.status_code == 499
    assert seen.get("stopped") and time.monotonic() - t0 < 5
    assert "req-12345678" not in registry


def test_completed_run_returns_report_and_unregisters(monkeypatch):
    monkeypatch.setattr(
        router.summarizer_service, "search_and_summarize",
        lambda *a, **k: {"summary": "ok", "count": 0, "events": [], "all_sources": [], "all_sources_complete": False},
    )
    out = asyncio.run(router.post_summarize(_req(), FakeRequest(), USER))
    assert out.summary == "ok"
    assert "req-12345678" not in registry


def test_digest_and_alert_callers_do_not_pass_cancel():
    import inspect
    from summarizer_backend.services import alert_session_runner, scheduler
    for mod in (scheduler, alert_session_runner):
        assert "cancel" not in inspect.getsource(mod)
    assert inspect.signature(svc.search_and_summarize).parameters["cancel"].default is None


def test_cancel_in_full_relevance_pass_not_swallowed(calls, monkeypatch):
    """The full relevance pass is wrapped in a broad except (an OpenSearch timeout there must not
    sink the report); a cancel raised inside it must still stop the run."""
    token = CancelToken()
    monkeypatch.setattr(svc, "_date_scoped_article_ids", lambda a, b, **k: [1, 2, 3])

    def cancelled_pass(*a, **k):
        token.cancel()
        raise SummarizeCancelled("endpoint")

    monkeypatch.setattr(svc, "_complete_relevant_sources", cancelled_pass)
    with pytest.raises(SummarizeCancelled):
        svc.search_and_summarize("a", "2026-01-01", "2026-01-02", cancel=token)


def test_llm_relevance_check_stops_on_cancel(monkeypatch):
    """A cancelled run must not be kept as "unchecked" by the LLM check's fail-open path."""
    token = CancelToken()
    token.cancel()

    class Hit:
        doc_id = "d1"; heading = "h"; chunk_text = "t"

    monkeypatch.setattr(svc, "make_llm_client", lambda **k: (_ for _ in ()).throw(AssertionError("no LLM call")))
    with pytest.raises(SummarizeCancelled):
        svc._llm_verify([Hit()], ["an event"], [], token)
