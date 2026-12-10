from __future__ import annotations

import asyncio
import contextvars
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from unified_chat.budgets import RequestBudget
from unified_chat.contracts import (
    BranchStatus,
    ChatMode,
    RequestContext,
    RetrievalQuery,
    SourcePlan,
    TimeScope,
)
from unified_chat.scheduler import BoundedIOScheduler, SchedulerCapacityError


def test_scheduler_releases_capacity_when_leaf_raises() -> None:
    scheduler = BoundedIOScheduler(max_workers=1, max_per_request=1, max_queued=0)

    def fail() -> None:
        raise RuntimeError("expected failure")

    async def run() -> None:
        with pytest.raises(RuntimeError, match="expected failure"):
            await scheduler.run_leaf("request-1", fail, timeout_s=1)
        assert await scheduler.run_leaf("request-1", lambda: "recovered", timeout_s=1) == "recovered"

    try:
        asyncio.run(run())
    finally:
        scheduler.shutdown()


def test_scheduler_propagates_caller_contextvars() -> None:
    scheduler = BoundedIOScheduler(max_workers=1, max_per_request=1, max_queued=0)
    marker = contextvars.ContextVar("test_marker", default="missing")

    async def run() -> None:
        marker.set("caller-context")
        assert await scheduler.run_leaf("request-2", marker.get, timeout_s=1) == "caller-context"

    try:
        asyncio.run(run())
    finally:
        scheduler.shutdown()


def test_scheduler_waiting_for_deployment_capacity_does_not_block_event_loop() -> None:
    import threading

    scheduler = BoundedIOScheduler(max_workers=1, max_per_request=2, max_queued=1)
    started, release = threading.Event(), threading.Event()

    def slow() -> str:
        started.set()
        release.wait(timeout=2)
        return "done"

    async def run() -> None:
        first = asyncio.create_task(scheduler.run_leaf("request-a", slow, timeout_s=1))
        while not started.is_set():
            await asyncio.sleep(0.001)
        second = asyncio.create_task(scheduler.run_leaf("request-b", lambda: "second", timeout_s=1))
        ticks = 0
        for _ in range(20):
            await asyncio.sleep(0.002)
            ticks += 1
        assert ticks == 20
        release.set()
        assert await first == "done"
        assert await second == "second"

    try:
        asyncio.run(run())
    finally:
        release.set()
        scheduler.shutdown()


def test_scheduler_retains_capacity_until_timed_out_worker_finishes() -> None:
    import threading

    scheduler = BoundedIOScheduler(max_workers=1, max_per_request=1, max_queued=0)
    started, release = threading.Event(), threading.Event()

    def slow() -> str:
        started.set()
        release.wait(timeout=2)
        return "done"

    async def run() -> None:
        with pytest.raises(asyncio.TimeoutError):
            await scheduler.run_leaf("request-3", slow, timeout_s=0.03)
        assert started.is_set()
        with pytest.raises(SchedulerCapacityError):
            await scheduler.run_leaf("request-4", lambda: "must-not-start", timeout_s=0.1)

    try:
        asyncio.run(run())
        release.set()
        # Let the completion callback return both deployment and request permits.
        import time

        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            try:
                assert asyncio.run(scheduler.run_leaf("request-5", lambda: "recovered", timeout_s=0.2)) == "recovered"
                break
            except SchedulerCapacityError:
                time.sleep(0.01)
        else:
            pytest.fail("timed-out worker did not release scheduler capacity")
    finally:
        release.set()
        scheduler.shutdown()


def _context(scope: TimeScope) -> RequestContext:
    return RequestContext(
        owner_id="owner-1",
        submitted_query="latest Nepal flood news",
        mode=ChatMode.NEWS,
        request_id=uuid4(),
        session_id=None,
        as_of=scope.as_of,
        scope=scope,
        deadline=time.monotonic() + 30,
    )


def test_news_one_sided_strict_scope_caps_native_bound_at_as_of() -> None:
    from unified_chat.adapters.news import _native_query_plan, _strict_timestamp_in_scope
    from rag_pipeline_updated.retrieval_clients import _inclusive_publication_range

    as_of = datetime(2026, 10, 6, 10, tzinfo=timezone.utc)
    start = as_of - timedelta(days=2)
    scope = TimeScope(
        as_of=as_of, start_utc=start, end_utc=None, strict=True,
        mode="relative_window", limitations=(),
    )
    context = _context(scope)
    plan = SourcePlan(
        source="news",
        subqueries=(RetrievalQuery(id="n1", semantic_query="updates", keyword_query="updates"),),
    )

    intent = _native_query_plan(plan, context).temporal_intent.for_subquery("n1")
    assert intent.precision == "timestamp"
    assert intent.start_at == start
    assert intent.end_at == as_of
    native_filter = _inclusive_publication_range(
        (intent.start_at.isoformat(), intent.end_at.isoformat()), intent.precision
    )
    assert native_filter["published_at"] == {
        "gte": start.isoformat(), "lte": as_of.isoformat(),
    }
    assert _strict_timestamp_in_scope(context, as_of - timedelta(microseconds=1))
    assert not _strict_timestamp_in_scope(context, as_of)
    assert not _strict_timestamp_in_scope(context, as_of + timedelta(seconds=1))


def test_news_adapter_uses_low_level_retrieval_and_strict_verified_time(monkeypatch) -> None:
    from rag_pipeline_updated.retrieval import EvidenceChunk, RetrievalCandidate, SearchHit
    from unified_chat.adapters import news

    as_of = datetime(2026, 10, 6, 10, tzinfo=timezone.utc)
    scope = TimeScope(
        as_of=as_of,
        start_utc=as_of - timedelta(hours=24),
        end_utc=as_of,
        strict=True,
        mode="relative_window",
        limitations=(),
    )
    context = _context(scope)
    plan = SourcePlan(
        source="news",
        subqueries=(RetrievalQuery(id="n1", semantic_query="Nepal floods", keyword_query="Nepal floods"),),
        coverage_goals=("recent reporting",),
    )

    def hit(doc_id: str, published_at: str, url: str) -> SearchHit:
        return SearchHit(
            doc_id=doc_id,
            article_id=doc_id,
            sourceurl=url,
            content_hash=f"hash-{doc_id}",
            source_domain="example.test",
            heading=f"headline {doc_id}",
            chunk_text=f"article text {doc_id}",
            score=1.0,
            source={
                "published_at": published_at,
                "published_at_confidence": "verified",
                "published_at_source": "publisher",
            },
        )

    in_scope = hit("in", "2026-10-06T09:00:00+00:00", "https://example.test/in")
    out_scope = hit("out", "2026-10-05T08:00:00+00:00", "https://example.test/out")
    pack = SimpleNamespace(
        chunks=(
            EvidenceChunk(in_scope, "primary", (), ("n1",), 1),
            EvidenceChunk(out_scope, "primary", (), ("n1",), 2),
        ),
        seeds=(RetrievalCandidate(in_scope, 1, None, 1.0), RetrievalCandidate(out_scope, 2, None, 0.5)),
        metrics=SimpleNamespace(total_s=0.01, opensearch_requests=1),
        recency_outcome=None,
        degradations=(),
    )

    class FakeRetrieval:
        def retrieve(self, query_plan):
            assert query_plan.original_query == context.submitted_query
            assert tuple(query.id for query in query_plan.analysis_branches[0].subqueries) == ("n1",)
            intent = query_plan.temporal_intent.for_subquery("n1")
            assert intent.precision == "timestamp"
            assert intent.start_at == scope.start_utc
            assert intent.end_at == scope.end_utc
            return pack

    monkeypatch.setattr(
        news, "_request_retrieval",
        lambda _pipeline, *, max_evidence, subquery_count: FakeRetrieval(),
    )
    adapter = news.NewsAdapter(pipeline_getter=lambda: object())
    result = asyncio.run(adapter.retrieve(plan, context, RequestBudget(timeout_seconds=10, reserve_seconds=1)))

    assert result.status == BranchStatus.PARTIAL
    assert [item.native_id for item in result.evidence] == ["scraped_articles:in"]
    assert result.evidence[0].id == "N-001"
    assert result.evidence[0].subquery_id == "n1"
    assert result.metrics["strict_scope_excluded"] == 1
    assert any("lacked a verified publication timestamp" in item for item in result.limitations)


def test_news_open_ended_non_strict_scope_does_not_overflow():
    # Live 2026-10-07: default_recent scope (start 90 d ago, no end, strict=False) raised
    # OverflowError in the native plan because the missing end became date.max.
    import uuid
    from datetime import datetime, timedelta, timezone
    from unified_chat.adapters.news import _native_query_plan
    from unified_chat.contracts import ChatMode, RequestContext, RetrievalQuery, SourcePlan, TimeScope
    now = datetime(2026, 10, 7, 9, 50, tzinfo=timezone.utc)
    scope = TimeScope(as_of=now, start_utc=now - timedelta(days=90), end_utc=None, strict=False, mode="default_recent")
    ctx = RequestContext(owner_id="1", submitted_query="latest news about jammu and kashmir", mode=ChatMode.NEWS,
                         request_id=uuid.uuid4(), session_id=uuid.uuid4(), as_of=now, scope=scope, deadline=0)
    plan = SourcePlan(source="news", subqueries=(RetrievalQuery(id="n1", semantic_query="Jammu Kashmir latest",
                                                                keyword_query="Jammu Kashmir"),), coverage_goals=("x",))
    qp = _native_query_plan(plan, ctx)
    intent = qp.temporal_intent.query_intent
    assert intent.end_date == now.date()
