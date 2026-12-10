from __future__ import annotations

import asyncio
import json
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

from unified_chat.adapters.social import SocialAdapter, _SocialRuntime, _db_timeout_ms
from unified_chat.budgets import RequestBudget
from unified_chat.contracts import (
    BranchStatus, ChatMode, RequestContext, RetrievalQuery, SourcePlan, TimeScope,
)


class _InlineScheduler:
    async def run_leaf(self, request_id, fn, *args, timeout_s, **kwargs):
        self.request_id = request_id
        self.timeout_s = timeout_s
        return fn(*args, **kwargs)


class _Runtime:
    def __init__(self, rows):
        self.rows = rows
        self.operations = None
        self.closed = False

    def vector_enabled(self):
        return True

    def embed_queries(self, queries):
        return [[0.1, 0.2] for _ in queries]

    def search_many(self, operations):
        self.operations = operations
        hits = [{"table": "reddit_posts", "pk": str(i), "score": 1.0, "rank": i + 1}
                for i in range(len(self.rows))]
        return [hits for _ in operations]

    def fetch_content(self, hits, context, query_authors=None):
        return {("reddit_posts", str(i)): row for i, row in enumerate(self.rows)}

    def rerank(self, query, documents):
        self.rerank_query = query
        return []

    def close(self):
        self.closed = True


def _context(*, strict=False):
    as_of = datetime(2026, 10, 6, 12, tzinfo=timezone.utc)
    scope = TimeScope(
        as_of=as_of,
        start_utc=as_of - timedelta(days=3) if strict else None,
        end_utc=None,
        strict=strict,
        mode="recent" if strict else "latest",
    )
    return RequestContext(
        owner_id="test-owner", submitted_query="social updates", mode=ChatMode.SOCIAL,
        request_id=uuid4(), as_of=as_of, scope=scope, deadline=time.monotonic() + 40,
    )


def _plan(*, platforms=("reddit",), author=None):
    return SourcePlan(source="social", subqueries=(RetrievalQuery(
        id="s1", semantic_query="social updates", keyword_query="social updates",
        platforms=platforms, author=author,
    ),))


def _row(timestamp, *, estimated=False, precision="exact", text="A relevant social post"):
    return {
        "text": text, "url": "https://example.test/post", "author": "acct",
        "timestamp": timestamp, "timestamp_is_estimated": estimated,
        "timestamp_precision": precision, "platform": "reddit",
    }


def test_social_adapter_returns_verified_evidence_and_honors_platform_alias():
    now = datetime(2026, 10, 6, 10, tzinfo=timezone.utc)
    runtime = _Runtime([_row(now)])
    scheduler = _InlineScheduler()
    result = asyncio.run(SocialAdapter(scheduler=scheduler, runtime_factory=lambda: runtime).retrieve(
        _plan(), _context(), RequestBudget(timeout_seconds=40, reserve_seconds=5),
    ))

    assert result.status == BranchStatus.COMPLETE
    assert len(result.evidence) == 1
    assert result.evidence[0].id == "S-001"
    assert result.evidence[0].timestamp_precision.value == "verified"
    assert result.covered_subqueries == ("s1",)
    assert scheduler.request_id
    assert runtime.closed
    assert result.metrics["raw_candidates"] <= 200


def test_strict_scope_excludes_uncertain_dates_and_ignores_ambient_scope(monkeypatch):
    import social_media_service.modules.social.pipeline.query_scope as query_scope

    monkeypatch.setattr(query_scope, "snapshot", lambda: ("1900-01-01", "1900-01-02"))
    now = datetime(2026, 10, 6, 10, tzinfo=timezone.utc)
    runtime = _Runtime([
        _row(now, estimated=True),
        _row(None),
        _row(now - timedelta(days=8)),
    ])
    result = asyncio.run(SocialAdapter(scheduler=_InlineScheduler(), runtime_factory=lambda: runtime).retrieve(
        _plan(), _context(strict=True), RequestBudget(timeout_seconds=40, reserve_seconds=5),
    ))

    assert result.status == BranchStatus.PARTIAL
    assert not result.evidence
    assert result.metrics["strict_time_excluded"] == 3
    assert "strict_time_excluded" in result.metrics
    assert result.limitations
    assert runtime.operations[0]["body"]["_source"] == ["table", "pk"]
    filters = runtime.operations[0]["body"]["query"]["bool"]["filter"]
    assert {"term": {"timestamp_is_estimated": False}} in filters
    ranges = [clause["range"]["timestamp"] for clause in filters if "range" in clause]
    assert ranges == [{"lt": _context(strict=True).as_of.isoformat(), "gte": _context(strict=True).scope.start_utc.isoformat()}]
    assert all("1900-01-01" not in str(value) for value in ranges)


def test_calendar_scope_admits_whole_day_but_not_boundary_day_or_estimated_time():
    from unified_chat.coverage import evaluate_coverage
    from unified_chat.synthesis import _usable
    from unified_chat.postprocess import coverage_summary

    context = _context(strict=True)
    calendar = context.model_copy(update={"scope": context.scope.model_copy(update={"allow_day_precision": True})})
    inside = datetime(2026, 10, 5, tzinfo=timezone.utc)
    boundary = datetime(2026, 10, 3, tzinfo=timezone.utc)
    runtime = _Runtime([_row(inside, precision="date_only"),
                        _row(boundary, precision="date_only"), _row(inside, estimated=True)])
    result = asyncio.run(SocialAdapter(scheduler=_InlineScheduler(), runtime_factory=lambda: runtime).retrieve(
        _plan(), calendar, RequestBudget(timeout_seconds=40, reserve_seconds=5)))
    assert len(result.evidence) == 1
    item = result.evidence[0]
    assert item.timestamp_precision.value == "day"
    assert evaluate_coverage(_plan(), result, calendar.scope).usable_evidence_ids == (item.id,)
    assert _usable(item, calendar)
    assert not _usable(item, context)  # Exact-hour policy still excludes date-only evidence.
    summary = coverage_summary(plans={"social": _plan()}, branches={"social": result}, scope=calendar.scope)
    assert summary["social"]["usable_hits"] == 1
    assert summary["social"]["unusable_time_evidence_ids"] == []


def test_author_is_exact_and_unknown_platform_fails_closed():
    calls = []
    now = datetime(2026, 10, 6, 10, tzinfo=timezone.utc)
    runtime = _Runtime([_row(now)])

    def factory():
        calls.append("created")
        return runtime

    adapter = SocialAdapter(scheduler=_InlineScheduler(), runtime_factory=factory)
    budget = RequestBudget(timeout_seconds=40, reserve_seconds=5)

    author_result = asyncio.run(adapter.retrieve(_plan(author="other-account"), _context(), budget))
    platform_result = asyncio.run(adapter.retrieve(_plan(platforms=("unregistered-network",)), _context(), budget))

    assert author_result.status == BranchStatus.PARTIAL
    assert not author_result.evidence
    assert platform_result.status == BranchStatus.PARTIAL
    assert calls == ["created"]


def test_unsupported_author_subquery_is_skipped_without_losing_other_query():
    now = datetime(2026, 10, 6, 10, tzinfo=timezone.utc)
    runtime = _Runtime([_row(now)])
    plan = SourcePlan(source="social", subqueries=(
        RetrievalQuery(
            id="author-query", semantic_query="posts by author", keyword_query="posts",
            platforms=("whatsapp_posts",), author="account",
        ),
        RetrievalQuery(id="general-query", semantic_query="social update", keyword_query="update",
                       platforms=("reddit",)),
    ))

    result = asyncio.run(SocialAdapter(
        scheduler=_InlineScheduler(), runtime_factory=lambda: runtime,
    ).retrieve(plan, _context(), RequestBudget(timeout_seconds=40, reserve_seconds=5)))

    assert len(result.evidence) == 1
    assert result.evidence[0].subquery_id == "general-query"
    assert result.status == BranchStatus.PARTIAL
    assert any("author-query" in note and "skipped" in note for note in result.limitations)


def _by_lane(rows, bm25_pks):
    """search_many for a fake runtime: the vector lane returns every row, the keyword lane only `bm25_pks`."""
    def search_many(operations):
        out = []
        for op in operations:
            keyword = "simple_query_string" in json.dumps(op["body"])
            pks = [i for i in range(len(rows)) if not keyword or i in bm25_pks]
            out.append([{"table": "reddit_posts", "pk": str(i), "score": 1.0, "rank": n + 1} for n, i in enumerate(pks)])
        return out
    return search_many


def test_rerank_runs_per_subquery_keeps_best_score_and_drops_unrelated_posts():
    now = datetime(2026, 10, 6, 10, tzinfo=timezone.utc)

    class Scored(_Runtime):
        queries = []

        def rerank(self, query, documents):
            self.queries.append(query)
            table = {"Balochistan attacks": {"Washuk operation": 0.9, "Bla Bla Bla": 0.01},
                     "BLA claims": {"Washuk operation": 0.2, "Bla Bla Bla": 0.04}}[query]
            return [{"index": i, "relevance_score": table[doc]} for i, doc in enumerate(documents)]

    runtime = Scored([_row(now, text="Washuk operation"), _row(now, text="Bla Bla Bla")])
    runtime.search_many = _by_lane(runtime.rows, bm25_pks={0})                 # "Bla Bla Bla" is a vector-only hit
    plan = SourcePlan(source="social", subqueries=(
        RetrievalQuery(id="s1", semantic_query="Balochistan attacks", keyword_query="Balochistan"),
        RetrievalQuery(id="s2", semantic_query="BLA claims", keyword_query="BLA"),
    ))
    result = asyncio.run(SocialAdapter(scheduler=_InlineScheduler(), runtime_factory=lambda: runtime).retrieve(
        plan, _context(), RequestBudget(timeout_seconds=40, reserve_seconds=5)))

    assert runtime.queries == ["Balochistan attacks", "BLA claims"]           # one rerank per subquery, never joined
    assert [(e.text, e.metadata["relevance"]) for e in result.evidence] == [("Washuk operation", 0.9)]
    assert result.metrics["low_relevance_dropped"] == 1                       # best 0.04 < 0.05


def test_keyword_lane_hits_stay_below_the_floor_vector_only_hits_do_not():
    """The reranker scores topical posts near 0 against a broad subquery ("recent discussions about China on X"
    gave a China Daily editorial 0.035): a post the keyword lane found contains the search terms and stays."""
    now = datetime(2026, 10, 6, 10, tzinfo=timezone.utc)

    class Scored(_Runtime):
        def rerank(self, query, documents):
            return [{"index": i, "relevance_score": {"China Daily editorial": 0.002, "unrelated neighbour": 0.001}[d]}
                    for i, d in enumerate(documents)]

    runtime = Scored([_row(now, text="China Daily editorial"), {**_row(now, text="unrelated neighbour"), "author": "other"}])
    runtime.search_many = _by_lane(runtime.rows, bm25_pks={0})
    result = asyncio.run(SocialAdapter(scheduler=_InlineScheduler(), runtime_factory=lambda: runtime).retrieve(
        _plan(), _context(), RequestBudget(timeout_seconds=40, reserve_seconds=5)))
    assert [e.text for e in result.evidence] == ["China Daily editorial"]
    assert result.metrics["low_relevance_dropped"] == 1


def test_a_page_with_no_usable_evidence_never_offers_the_same_page_again():
    """It used to answer "result cap reached" with a cursor at the same offset, so "continue" repeated the same
    empty page forever."""
    now = datetime(2026, 10, 6, 10, tzinfo=timezone.utc)

    class Unrelated(_Runtime):
        def rerank(self, query, documents):
            return [{"index": i, "relevance_score": 0.001} for i in range(len(documents))]

    runtime = Unrelated([_row(now, text=f"post {i}") for i in range(5)])      # one author: diversity keeps 3
    runtime.search_many = _by_lane(runtime.rows, bm25_pks=set())                # all vector-only, all below the floor
    result = asyncio.run(SocialAdapter(scheduler=_InlineScheduler(), runtime_factory=lambda: runtime).retrieve(
        _plan(), _context(), RequestBudget(timeout_seconds=40, reserve_seconds=5)))
    assert result.evidence == ()
    assert result.incomplete_reason is None and result.has_more is False and result.continuation is None


def test_native_metadata_fetch_sets_transaction_local_timeouts_and_rolls_back(monkeypatch):
    import social_media_service.modules.social.infrastructure.db as db

    class Cursor:
        def __init__(self, statements):
            self.statements = statements
            self.closed = False

        def execute(self, statement, params=None):
            self.statements.append((statement.strip(), params))

        def fetchall(self):
            return []

        def close(self):
            self.closed = True

        def __enter__(self):
            return self

        def __exit__(self, *_):
            self.close()
            return False

    statements = []
    cursor = Cursor(statements)

    class Pool:
        def __init__(self):
            self.discarded = False

        def putconn(self, _conn, close=False):
            self.discarded = close

    class Connection:
        def __init__(self):
            self._conn = object()
            self._pool = Pool()
            self.closed = False
            self.cleanup_cursor = None

        def cursor(self):
            assert cursor.closed
            self.cleanup_cursor = Cursor(statements)
            return self.cleanup_cursor

        def close(self):
            self.closed = True

    connection = Connection()
    monkeypatch.setattr(db, "get_connection", lambda: connection)
    monkeypatch.setattr(db, "dict_cursor", lambda _conn: cursor)

    context = _context(strict=True)
    _SocialRuntime.fetch_content(
        object(), [{"table": "reddit_posts", "pk": "42", "subquery_ids": {"s1"}}],
        context, {"s1": None},
    )

    sql = [statement for statement, _ in statements]
    assert sql[0] == "BEGIN READ ONLY"
    timeout_stmt = next(params for statement, params in statements if "set_config" in statement)
    assert timeout_stmt == (f"{_db_timeout_ms()}ms", "500ms")
    assert sql[-1] == "ROLLBACK"
    assert connection.cleanup_cursor.closed
    assert connection.closed
    assert not connection._pool.discarded
