"""Paginated adapter contract: cursors, keyset listings, exclude-continuation, partial resume, re-fetch."""
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from unified_chat.adapters import news as N
from unified_chat.adapters import social as S
from unified_chat.budgets import RequestBudget
from unified_chat.contracts import (
    BranchResult, BranchStatus, ChatMode, EvidenceItem, RequestContext, RetrievalQuery, SourcePlan, TimeScope,
    TimestampPrecision,
)
from unified_chat.pagination import MAX_EXCLUDED_IDS, PageCursor, decode_cursor, encode_cursor, exclude_cursor
from unified_chat.tracing import evidence_documents

AS_OF = datetime(2026, 10, 14, 12, tzinfo=timezone.utc)
BUDGET = lambda: RequestBudget(timeout_seconds=40, reserve_seconds=5)  # noqa: E731


def _ctx(q="social updates", mode=ChatMode.SOCIAL):
    scope = TimeScope(as_of=AS_OF, start_utc=None, end_utc=None, strict=False, mode="latest")
    return RequestContext(owner_id="t", submitted_query=q, mode=mode, request_id=uuid4(), as_of=AS_OF,
                          scope=scope, deadline=time.monotonic() + 40)


class _Inline:
    async def run_leaf(self, request_id, fn, *args, timeout_s, **kwargs):
        return fn(*args, **kwargs)


class _Timeout:
    async def run_leaf(self, *a, **k):
        raise asyncio.TimeoutError


# --- cursor encoding -------------------------------------------------------------------------------

def test_cursor_roundtrip_and_strict_validation():
    c = exclude_cursor("social", ["a:1", "a:2"], 30)
    page = decode_cursor(c, source="social", kind="exclude")
    assert page.ids == ("a:1", "a:2") and page.offset == 30
    keyset = encode_cursor(PageCursor(kind="keyset", source="social", authors={"s1": "bob"},
                                      positions={"s1|t": (AS_OF, "9")}, total=5))
    got = decode_cursor(keyset, source="social", kind="keyset")
    assert got.positions["s1|t"] == (AS_OF, "9") and got.total == 5


@pytest.mark.parametrize("bad", [None, "", "x", "not a cursor!!", 12, "A" * 40, b"bytes", "é" * 30])
def test_garbage_cursor_is_ignored(bad):
    assert decode_cursor(bad, source="social") is None


def test_tampered_foreign_and_overlong_cursors_are_ignored():
    good = exclude_cursor("social", ["a:1"], 0)
    flipped = ("B" if good[0] != "B" else "C") + good[1:]
    assert decode_cursor(flipped, source="social") is None                # checksum mismatch
    assert decode_cursor(good, source="news") is None                     # other source
    assert decode_cursor(good, source="social", kind="keyset") is None    # other kind
    assert decode_cursor(good + "0", source="social") is None
    assert decode_cursor("A" * 20000, source="social") is None
    # semantically invalid payload with a valid checksum is still rejected
    import base64, hashlib
    body = base64.urlsafe_b64encode(json.dumps({"v": 1, "kind": "keyset", "source": "social", "ids": ["x"]}).encode()).decode().rstrip("=")
    assert decode_cursor(body + hashlib.sha256(body.encode()).hexdigest()[:12], source="social") is None


def test_exclude_cursor_bounds_ids():
    c = exclude_cursor("news", [f"t:{i}" for i in range(500)], 9999)
    page = decode_cursor(c, source="news")
    assert len(page.ids) == MAX_EXCLUDED_IDS and page.ids[-1] == "t:499" and page.offset <= 300


# --- cursors never reach model-facing serialization --------------------------------------------------

def test_continuation_is_excluded_from_every_serialization():
    cursor = exclude_cursor("social", ["reddit_posts:SECRET-ID"], 30)
    item = EvidenceItem(id="S-001", source="social", native_id="reddit_posts:1", text="hello",
                        timestamp_precision=TimestampPrecision.VERIFIED, subquery_id="s1")
    branch = BranchResult(source="social", status=BranchStatus.PARTIAL, evidence=(item,), has_more=True,
                          estimated_total=47, continuation=cursor, incomplete_reason="cap")
    assert branch.continuation == cursor                      # server code can still read it
    assert cursor not in json.dumps(branch.model_dump(mode="json"))
    assert cursor not in branch.model_dump_json()
    assert cursor not in repr(branch) and cursor not in str(branch.model_dump())
    dumped = branch.model_dump(mode="json")
    assert dumped["has_more"] is True and dumped["estimated_total"] == 47 and "continuation" not in dumped
    from unified_chat.synthesis import _branch_payload
    assert cursor not in json.dumps(_branch_payload({"social": branch}))
    assert cursor not in json.dumps(evidence_documents(branch.evidence))
    BranchResult.model_validate(dumped)                       # round-trips without the cursor


def test_trace_branch_output_has_no_cursor():
    from unified_chat import service
    cursor = exclude_cursor("social", ["reddit_posts:SECRET-ID"], 0)
    seen = []
    orig_io, orig_attrs = service.set_io, service.set_span_attributes
    service.set_io = lambda target, input=None, output=None: seen.append(output)
    service.set_span_attributes = lambda target, attrs: seen.append(attrs)
    try:
        service._trace_branch(object(), BranchResult(source="social", status=BranchStatus.PARTIAL, continuation=cursor, has_more=True))
    finally:
        service.set_io, service.set_span_attributes = orig_io, orig_attrs
    assert seen and cursor not in json.dumps(seen, default=str)


# --- Social author listing: keyset ------------------------------------------------------------------

class _ListRuntime:
    """posts: (table, pk) -> (author, ts, text). Implements keyset `after` like the SQL does."""

    def __init__(self, posts, count=True):
        self.posts = posts
        self.calls = []
        self.count = count

    def list_author_pks(self, table, author, context, limit, after=None):
        self.calls.append((table, limit, after))
        rows = [(int(pk), ts) for (t, pk), (a, ts, _) in self.posts.items() if t == table and a.lower() == author.lower()]
        rows.sort(key=lambda r: (r[1], r[0]), reverse=True)
        if after is not None:
            rows = [r for r in rows if (r[1], r[0]) < (after[0], int(after[1]))]
        return [str(pk) for pk, _ in rows[:limit]]

    def fetch_content(self, hits, context, authors):
        return {(h["table"], h["pk"]): {"text": self.posts[(h["table"], h["pk"])][2], "url": "https://x.test/p",
                                        "author": self.posts[(h["table"], h["pk"])][0],
                                        "timestamp": self.posts[(h["table"], h["pk"])][1],
                                        "platform": "twitter", "timestamp_precision": "exact"} for h in hits}

    def count_author_posts(self, table, author, context):
        if not self.count:
            return None
        return sum(1 for (t, _), (a, _, _) in self.posts.items() if t == table and a.lower() == author.lower())


def _list_plan(tables=("tw",)):
    return SourcePlan(source="social", subqueries=(RetrievalQuery(
        id="s1", semantic_query="p", keyword_query="p", author="Bob", platforms=tuple(tables)),))


def _page(adapter, rt, plan, tables, n, cursor):
    return adapter._author_listing(plan, _ctx("latest 3 posts from @Bob"), rt, {"s1": tables}, [], n, cursor)


def _walk(rt, plan, tables, n):
    adapter = S.SocialAdapter(runtime_factory=lambda: rt)
    pages, cursor = [], None
    for _ in range(20):
        res = _page(adapter, rt, plan, tables, n, cursor)
        pages.append(res)
        if not res.has_more:
            return pages
        assert res.continuation
        cursor = res.continuation
    raise AssertionError("did not terminate")


def test_listing_pages_have_no_duplicates_or_gaps_with_timestamp_ties():
    tie = AS_OF - timedelta(days=1)
    posts = {("tw", str(i)): ("Bob", tie if i <= 6 else AS_OF - timedelta(days=i), f"post {i}") for i in range(1, 11)}
    pages = _walk(_ListRuntime(posts), _list_plan(), ("tw",), 3)
    ids = [e.native_id for p in pages for e in p.evidence]
    assert len(ids) == len(set(ids)) == 10                       # every post exactly once
    assert [len(p.evidence) for p in pages] == [3, 3, 3, 1]
    # within the tied timestamp, pk DESC decides; overall order is (ts DESC, pk DESC)
    expected = sorted(posts, key=lambda k: (posts[k][1], int(k[1])), reverse=True)
    assert ids == [f"{t}:{pk}" for t, pk in expected]
    assert [p.has_more for p in pages] == [True, True, True, False]
    assert pages[-1].continuation is None


def test_listing_exact_multiple_has_no_phantom_next_page():
    posts = {("tw", str(i)): ("Bob", AS_OF - timedelta(days=i), f"post {i}") for i in range(1, 7)}
    pages = _walk(_ListRuntime(posts), _list_plan(), ("tw",), 3)
    assert [len(p.evidence) for p in pages] == [3, 3] and not pages[-1].has_more


def test_listing_estimated_total_and_unknown_total():
    posts = {("tw", str(i)): ("Bob", AS_OF - timedelta(days=i), f"post {i}") for i in range(1, 8)}
    pages = _walk(_ListRuntime(posts), _list_plan(), ("tw",), 3)
    assert {p.estimated_total for p in pages} == {7}             # taken once, carried by the cursor
    pages = _walk(_ListRuntime(posts, count=False), _list_plan(), ("tw",), 3)
    assert all(p.estimated_total is None for p in pages)


def test_listing_across_two_tables_keeps_a_position_per_table():
    posts = {}
    for i in range(1, 6):
        posts[("tw", str(i))] = ("Bob", AS_OF - timedelta(hours=2 * i), f"tw {i}")
        posts[("fb", str(i))] = ("Bob", AS_OF - timedelta(hours=2 * i), f"fb {i}")   # ties across tables
    plan = _list_plan(("tw", "fb"))
    pages = _walk(_ListRuntime(posts), plan, ("tw", "fb"), 4)
    ids = [e.native_id for p in pages for e in p.evidence]
    assert len(ids) == len(set(ids)) == 10


def test_listing_bad_cursor_is_treated_as_first_page_and_cursor_params_are_used():
    posts = {("tw", str(i)): ("Bob", AS_OF - timedelta(days=i), f"post {i}") for i in range(1, 8)}
    rt = _ListRuntime(posts)
    adapter = S.SocialAdapter(runtime_factory=lambda: rt)
    first = _page(adapter, rt, _list_plan(), ("tw",), 3, "garbage")
    assert [e.native_id for e in first.evidence] == ["tw:1", "tw:2", "tw:3"] and rt.calls[0][2] is None
    # author comes from the cursor, not from the (possibly changed) plan
    second = _page(adapter, rt, SourcePlan(source="social", subqueries=(RetrievalQuery(
        id="s1", semantic_query="p", keyword_query="p", author="Someone", platforms=("tw",)),)),
        ("tw",), 3, first.continuation)
    assert [e.native_id for e in second.evidence] == ["tw:4", "tw:5", "tw:6"]
    assert rt.calls[-1][1] == 4                                  # n + 1 rows requested for has_more


def test_exclude_cursor_is_not_used_as_a_listing_cursor():
    posts = {("tw", str(i)): ("Bob", AS_OF - timedelta(days=i), f"post {i}") for i in range(1, 5)}
    rt = _ListRuntime(posts)
    res = _page(S.SocialAdapter(runtime_factory=lambda: rt), rt, _list_plan(), ("tw",), 3, exclude_cursor("social", ["tw:1"], 0))
    assert [e.native_id for e in res.evidence] == ["tw:1", "tw:2", "tw:3"]


# --- Social semantic/keyword: exclude + rank window --------------------------------------------------

class _SearchRuntime:
    def __init__(self, total=80):
        self.total = total
        self.sizes = []
        self.closed = 0
        self.fail = False

    def vector_enabled(self):
        return False

    def search_many(self, operations):
        if self.fail:
            raise RuntimeError("down")
        self.sizes.append([op["body"]["size"] for op in operations])
        return [[{"table": "reddit_posts", "pk": str(i), "score": 1.0}
                 for i in range(1, min(self.total, op["body"]["size"]) + 1)] for op in operations]

    def fetch_content(self, hits, context, query_authors=None):
        return {(h["table"], h["pk"]): {"text": f"post {h['pk']}", "url": "https://r.test/p", "author": "a",
                                        "timestamp": AS_OF - timedelta(days=int(h["pk"])), "platform": "reddit",
                                        "timestamp_precision": "exact"} for h in hits}

    def rerank(self, query, documents):
        return []

    def close(self):
        self.closed += 1


def _sem_plan():
    return SourcePlan(source="social", subqueries=(RetrievalQuery(
        id="s1", semantic_query="floods", keyword_query="floods", platforms=("reddit_posts",)),))


def _run(rt, cursor=None, scheduler=None):
    return asyncio.run(S.SocialAdapter(scheduler=scheduler or _Inline(), runtime_factory=lambda: rt).retrieve(
        _sem_plan(), _ctx(), BUDGET(), cursor))


def test_social_continuation_excludes_prior_ids_and_advances_window():
    rt = _SearchRuntime()
    first = _run(rt)
    assert first.evidence and first.has_more and first.continuation
    second = _run(rt, first.continuation)
    a, b = {e.native_id for e in first.evidence}, {e.native_id for e in second.evidence}
    assert b and not (a & b)                                     # no duplicate across consecutive pages
    assert first.estimated_total is None
    # the rank window widens/advances; cursor ids accumulate
    assert max(rt.sizes[1]) >= max(rt.sizes[0])
    page = decode_cursor(second.continuation, source="social", kind="exclude") if second.continuation else None
    if page:
        assert a <= set(page.ids) and b <= set(page.ids)


def test_social_pool_exhausted_ends_pagination():
    rt = _SearchRuntime(total=5)
    seen, cursor, pages = [], None, 0
    while True:
        res = _run(rt, cursor)
        pages += 1
        seen += [e.native_id for e in res.evidence]
        if not res.has_more:
            assert res.continuation is None
            break
        cursor = res.continuation
        assert pages < 10
    assert sorted(seen) == [f"reddit_posts:{i}" for i in range(1, 6)] and pages >= 2   # per-platform quota pages it
    again = _run(rt, exclude_cursor("social", seen, 0))
    assert not again.evidence and not again.has_more


def test_social_garbage_or_news_cursor_means_first_page():
    rt = _SearchRuntime()
    base = [e.native_id for e in _run(rt).evidence]
    assert [e.native_id for e in _run(rt, "garbage").evidence] == base
    assert [e.native_id for e in _run(rt, exclude_cursor("news", ["reddit_posts:1"], 0)).evidence] == base


def test_social_failed_branch_is_resumable_with_incoming_cursor():
    rt = _SearchRuntime()
    first = _run(rt)
    rt.fail = True
    failed = _run(rt, first.continuation)
    assert failed.status == BranchStatus.DEPENDENCY_ERROR and failed.incomplete_reason == "error"
    assert failed.continuation == first.continuation             # resume where we were
    fresh = _run(rt)                                             # no cursor: a fresh empty one is minted
    assert decode_cursor(fresh.continuation, source="social").ids == ()


def test_social_timeout_is_resumable():
    res = _run(_SearchRuntime(), None, scheduler=_Timeout())
    assert res.status == BranchStatus.BUDGET_EXHAUSTED and res.incomplete_reason == "timeout"
    assert decode_cursor(res.continuation, source="social") is not None
    kept = exclude_cursor("social", ["reddit_posts:3"], 30)
    assert _run(_SearchRuntime(), kept, scheduler=_Timeout()).continuation == kept


# --- Social re-fetch ---------------------------------------------------------------------------------

def test_social_fetch_items_uses_content_fetch_only_and_drops_unauthorized_tables():
    rt = _SearchRuntime()
    rt.search_many = lambda ops: (_ for _ in ()).throw(AssertionError("re-fetch must not search"))
    rt.embed_queries = rt.search_many
    adapter = S.SocialAdapter(scheduler=_Inline(), runtime_factory=lambda: rt)
    ids = ["reddit_posts:3", "twitter_posts:1", "nope_table:1", "reddit_posts:2", "reddit_posts:bad id!", "reddit_posts:3"]
    items = asyncio.run(adapter.fetch_items(ids, _ctx(), BUDGET(), allowed_tables={"reddit_posts"}))
    assert [i.native_id for i in items] == ["reddit_posts:3", "reddit_posts:2"]     # input order, deduped
    assert [i.id for i in items] == ["S-001", "S-002"] and items[0].text == "post 3" and rt.closed == 1
    none = asyncio.run(adapter.fetch_items(["twitter_posts:1"], _ctx(), BUDGET(), allowed_tables={"reddit_posts"}))
    assert none == []


# --- News --------------------------------------------------------------------------------------------

def _hit(i, ts="2026-10-13T09:00:00+00:00"):
    from rag_pipeline_updated.retrieval import SearchHit
    return SearchHit(doc_id=f"scraped_articles-{i}", article_id=i, sourceurl=f"https://e.test/{i}", content_hash=f"h{i}",
                     source_domain="e.test", heading=f"h{i}", chunk_text=f"text {i}", score=1.0,
                     source={"published_at": ts, "published_at_confidence": "verified", "published_at_source": "publisher"})


def _news_pack(n):
    from rag_pipeline_updated.retrieval import EvidenceChunk, RetrievalCandidate
    hits = [_hit(i) for i in range(1, n + 1)]
    return SimpleNamespace(
        chunks=tuple(EvidenceChunk(h, "primary", (), ("n1",), i) for i, h in enumerate(hits, 1)),
        seeds=tuple(RetrievalCandidate(h, i, None, 1.0) for i, h in enumerate(hits, 1)),
        metrics=SimpleNamespace(total_s=0.01), recency_outcome=None, degradations=())


def _news_plan():
    return SourcePlan(source="news", subqueries=(RetrievalQuery(id="n1", semantic_query="x", keyword_query="x"),))


def _news_run(monkeypatch, pack, cursor=None, windows=None):
    class FakeRetrieval:
        def retrieve(self, plan):
            return pack

    def fake(_pipeline, *, max_evidence, subquery_count):
        windows.append(max_evidence) if windows is not None else None
        return FakeRetrieval()

    monkeypatch.setattr(N, "_request_retrieval", fake)
    return asyncio.run(N.NewsAdapter(pipeline_getter=lambda: object(), scheduler=_Inline()).retrieve(
        _news_plan(), _ctx(mode=ChatMode.NEWS), BUDGET(), cursor))


def test_news_pages_do_not_repeat_articles_and_window_widens(monkeypatch):
    windows = []
    first = _news_run(monkeypatch, _news_pack(45), windows=windows)
    assert len(first.evidence) == 20 and first.has_more and first.continuation
    second = _news_run(monkeypatch, _news_pack(45), first.continuation, windows)
    third = _news_run(monkeypatch, _news_pack(45), second.continuation, windows)
    ids = [e.native_id for p in (first, second, third) for e in p.evidence]
    assert len(ids) == len(set(ids)) == 45
    assert windows == [20, 40, 60]                       # max_evidence + already-returned count
    assert [p.has_more for p in (first, second, third)] == [True, True, False]
    assert third.continuation is None and third.incomplete_reason is None
    assert first.incomplete_reason == "cap"


def test_news_bad_cursor_ignored_and_failure_is_resumable(monkeypatch):
    first = _news_run(monkeypatch, _news_pack(5), "garbage")
    assert len(first.evidence) == 5 and not first.has_more
    cursor = exclude_cursor("news", ["scraped_articles:1"], 1)

    def boom(*a, **k):
        raise RuntimeError("down")
    monkeypatch.setattr(N, "_request_retrieval", boom)
    failed = asyncio.run(N.NewsAdapter(pipeline_getter=lambda: object(), scheduler=_Inline()).retrieve(
        _news_plan(), _ctx(mode=ChatMode.NEWS), BUDGET(), cursor))
    assert failed.status == BranchStatus.DEPENDENCY_ERROR and failed.incomplete_reason == "error"
    assert failed.continuation == cursor
    timed_out = asyncio.run(N.NewsAdapter(pipeline_getter=lambda: object(), scheduler=_Timeout()).retrieve(
        _news_plan(), _ctx(mode=ChatMode.NEWS), BUDGET(), None))
    assert timed_out.incomplete_reason == "timeout" and decode_cursor(timed_out.continuation, source="news")


def test_news_fetch_items_mget_only_and_respects_allowed_tables():
    calls = []

    class Backend:
        def mget_chunks(self, ids):
            calls.append(list(ids))
            return [_hit(int(i.split("-")[-1])) for i in ids if i.startswith("scraped_articles-")][::-1]

    class Retrieval:
        backend = Backend()
        profile = SimpleNamespace(grain="article")

        def retrieve(self, plan):
            raise AssertionError("re-fetch must not search")

    adapter = N.NewsAdapter(pipeline_getter=lambda: SimpleNamespace(retrieval=Retrieval()), scheduler=_Inline())
    items = asyncio.run(adapter.fetch_items(
        ["scraped_articles:2", "scraped_articles_trusted:9", "scraped_articles:1", "bad id:1"],
        _ctx(mode=ChatMode.NEWS), BUDGET(), allowed_tables={"scraped_articles"}))
    assert calls == [["scraped_articles-2", "scraped_articles-1"]]
    assert [i.native_id for i in items] == ["scraped_articles:2", "scraped_articles:1"]   # input order
    assert asyncio.run(adapter.fetch_items(["scraped_articles_trusted:9"], _ctx(mode=ChatMode.NEWS),
                                           allowed_tables={"scraped_articles"})) == []
    assert len(calls) == 1                                                                 # nothing allowed -> no I/O


def test_page_size_follows_the_follow_up_message():
    # Live 21/10/2026: "give next 20" returned 10, because only "<n> posts" was recognised and the continue
    # turn's standalone query is the goal's original question.
    from types import SimpleNamespace
    from unified_chat.adapters.social import DEFAULT_LISTING_SIZE, MAX_EVIDENCE, _listing_size
    stored = "What are all the X posts by @handle_a in last month?"
    ctx = lambda msg: SimpleNamespace(submitted_query=msg, standalone_query=stored)
    assert _listing_size(ctx("give next 20")) == 20
    assert _listing_size(ctx("5 more please")) == 5
    assert _listing_size(ctx("another 3 posts")) == 3
    assert _listing_size(ctx("get the next 10 posts")) == 10
    assert _listing_size(ctx("next 90")) == MAX_EVIDENCE
    assert _listing_size(ctx("more")) == DEFAULT_LISTING_SIZE
