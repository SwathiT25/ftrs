"""SATP lane of the unified News branch (adapters/satp.py) and the relevance/trust metadata it feeds."""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

from unified_chat.budgets import RequestBudget
from unified_chat.contracts import ChatMode, RequestContext, RetrievalQuery, SourcePlan, TimeScope, TimestampPrecision

AS_OF = datetime(2026, 10, 27, 10, tzinfo=timezone.utc)
PLAN = SourcePlan(source="news", coverage_goals=("recent",), subqueries=(
    RetrievalQuery(id="n1", semantic_query="Maoist attacks in Chhattisgarh", keyword_query="Maoist Chhattisgarh"),))


def _context(*, start=None, end=None, strict=False):
    scope = TimeScope(as_of=AS_OF, start_utc=start, end_utc=end, strict=strict, allow_day_precision=True, mode="test")
    return RequestContext(owner_id="1", submitted_query="Maoist attacks", mode=ChatMode.NEWS, request_id=uuid4(),
                          session_id=None, as_of=AS_OF, scope=scope, deadline=time.monotonic() + 30)


def _doc(doc_id, date, title="Maoist killed in Chhattisgarh"):
    return {"_id": doc_id, "_source": {"title": title, "content": f"text {doc_id}", "event_date": date, "country": "India",
                                       "doc_type": "terrorism_update", "source_table": "satp_terrorism_updates",
                                       "url": f"https://www.satp.org/terrorism-update/{doc_id}", "source_domain": "www.satp.org"}}


class FakeBackend:
    def __init__(self, docs):
        self.docs, self.bodies = docs, []

    def _post(self, path, body):
        self.bodies.append((path, body))
        if "/_mget" in path:
            return {"docs": [{"_id": d["_id"], "found": True, "_source": d["_source"]} for d in self.docs if d["_id"] in body["ids"]]}
        return {"hits": {"hits": self.docs}}


class FakeEmbedder:
    def embed(self, texts):
        return [[0.1] * 4 for _ in texts]


class FakeReranker:
    def __init__(self, scores):
        self.scores = scores

    def rerank(self, query, documents):
        return [self.scores[doc.split("text ")[-1]] for doc in documents]


def test_search_reranks_drops_irrelevant_and_applies_scope_and_exclusions():
    from unified_chat.adapters.satp import search_satp

    docs = [_doc("terrorism_update-1", "2026-10-20"), _doc("terrorism_update-2", "2026-10-21"),
            _doc("incident-3", "2026-10-22"), _doc("terrorism_update-4", "2026-10-23")]
    backend = FakeBackend(docs)
    reranker = FakeReranker({"terrorism_update-1": 0.4, "terrorism_update-2": 0.9, "incident-3": 0.01, "terrorism_update-4": 0.7})
    hits = search_satp(backend, FakeEmbedder(), reranker, PLAN, _context(start=AS_OF - timedelta(days=30)),
                       index="satp-v1", exclude=("satp:terrorism_update-9", "scraped_articles:5"), limit=2)

    assert [h["doc_id"] for h in hits] == ["terrorism_update-2", "terrorism_update-4"]   # by score, cut at limit
    assert hits[0]["score"] == 0.9 and hits[0]["precision"] == TimestampPrecision.DAY
    assert hits[0]["published_at"] == datetime(2026, 10, 21, tzinfo=timezone.utc)
    knn, bm25 = backend.bodies[0][1]["query"]["knn"]["embedding"], backend.bodies[1][1]["query"]["bool"]
    assert knn["filter"]["bool"]["filter"] == [{"range": {"event_date": {"gte": "2026-09-27"}}}]
    assert bm25["must_not"] == [{"ids": {"values": ["terrorism_update-9"]}}]       # only SATP ids are excluded
    assert all(path == "satp-v1/_search" for path, _ in backend.bodies)


def test_strict_scope_drops_undated_and_out_of_window_hits():
    from unified_chat.adapters.satp import search_satp

    docs = [_doc("terrorism_update-1", None), _doc("terrorism_update-2", "2026-10-25")]
    reranker = FakeReranker({"terrorism_update-1": 0.9, "terrorism_update-2": 0.8})
    hits = search_satp(FakeBackend(docs), FakeEmbedder(), reranker, PLAN,
                       _context(start=AS_OF - timedelta(days=7), end=AS_OF, strict=True), index="satp-v1")
    assert [h["doc_id"] for h in hits] == ["terrorism_update-2"]


def test_strict_windows_of_a_week_or_more_admit_whole_days():
    from unified_chat.intake import IntakeDecision

    def scope(days):
        return IntakeDecision(action="retrieve", start_utc=AS_OF - timedelta(days=days), end_utc=AS_OF,
                              strict=True, time_mode="relative_window").scope(AS_OF)

    inside, edge = datetime(2026, 10, 20, tzinfo=timezone.utc), datetime(2026, 7, 29, tzinfo=timezone.utc)
    three_months, two_days = scope(90), scope(2)
    assert three_months.allow_day_precision and three_months.admits(inside, TimestampPrecision.DAY)
    assert not three_months.admits(edge, TimestampPrecision.DAY)        # day only partly inside: still excluded
    assert not two_days.allow_day_precision                              # short windows keep exact instants


def test_reranker_refusal_is_retried_with_shorter_text():
    from unified_chat.adapters.satp import search_satp

    class Picky:
        def __init__(self):
            self.lengths = []

        def rerank(self, query, documents):
            self.lengths.append(max(map(len, documents)))
            if self.lengths[-1] > 700:
                raise RuntimeError("400 Bad Request: maximum context length is 512 tokens")
            return [0.8 for _ in documents]

    doc = _doc("terrorism_update-1", "2026-10-20")
    doc["_source"]["content"] = "x" * 3000
    reranker = Picky()
    hits = search_satp(FakeBackend([doc]), FakeEmbedder(), reranker, PLAN, _context(), index="satp-v1")
    assert reranker.lengths == [1200, 600]          # first 1,200 chars, then one retry at 600
    assert [(h["doc_id"], h["score"]) for h in hits] == [("terrorism_update-1", 0.8)]


def test_no_reranker_means_no_satp_hits():
    from unified_chat.adapters.satp import search_satp

    backend = FakeBackend([_doc("terrorism_update-1", "2026-10-20")])
    assert search_satp(backend, FakeEmbedder(), None, PLAN, _context(), index="satp-v1") == []
    assert backend.bodies == []


def _news_pack():
    from rag_pipeline_updated.retrieval import EvidenceChunk, RetrievalCandidate, SearchHit

    def hit(doc_id, table):
        return SearchHit(doc_id=f"{table}-{doc_id}", article_id=doc_id, sourceurl=f"https://example.test/{doc_id}",
                         content_hash="h", source_domain="example.test", heading=f"headline {doc_id}",
                         chunk_text="body", score=1.0, source_table=table,
                         source={"published_at": "2026-10-26T09:00:00+00:00", "published_at_confidence": "verified",
                                 "published_at_source": "publisher"})

    plain, trusted = hit("1", "scraped_articles"), hit("2", "scraped_articles_trusted")
    return SimpleNamespace(
        chunks=(EvidenceChunk(plain, "primary", (), ("n1",), 1), EvidenceChunk(trusted, "primary", (), ("n1",), 2)),
        seeds=(RetrievalCandidate(plain, 1, None, 0.5, rerank_score=0.31), RetrievalCandidate(trusted, 2, None, 0.4)),
        metrics=SimpleNamespace(total_s=0.01), recency_outcome=None, degradations=())


class _Inline:
    async def run_leaf(self, _request_id, fn, *, timeout_s):
        return fn()


def _adapter(monkeypatch, satp_result, pipeline=None):
    from unified_chat.adapters import news

    pack = _news_pack()
    monkeypatch.setattr(news, "_request_retrieval", lambda *_a, **_k: SimpleNamespace(retrieve=lambda _plan: pack))
    calls = []

    def fake_search(*args, **kwargs):
        calls.append(kwargs)
        if isinstance(satp_result, Exception):
            raise satp_result
        return satp_result

    monkeypatch.setattr(news, "search_satp", fake_search)
    live = SimpleNamespace(backend=object(), embedder=object(), reranker=None)
    getter = (lambda: pipeline) if pipeline is not None else (lambda: SimpleNamespace(retrieval=live))
    return news.NewsAdapter(pipeline_getter=getter, scheduler=_Inline()), calls


def test_news_branch_appends_satp_as_trusted_and_carries_relevance(monkeypatch):
    satp_hit = {"doc_id": "terrorism_update-7", "source": _doc("terrorism_update-7", "2026-10-25")["_source"],
                "score": 0.93, "subquery_id": "n1", "published_at": datetime(2026, 10, 25, tzinfo=timezone.utc),
                "precision": TimestampPrecision.DAY}
    adapter, calls = _adapter(monkeypatch, [satp_hit])
    result = asyncio.run(adapter.retrieve(PLAN, _context(), RequestBudget(timeout_seconds=10, reserve_seconds=1)))

    assert [e.id for e in result.evidence] == ["N-001", "N-002", "N-003"]
    assert [e.native_id for e in result.evidence] == [
        "scraped_articles:1", "scraped_articles_trusted:2", "satp:terrorism_update-7"]
    meta = [(e.metadata["relevance"], e.metadata["trusted"]) for e in result.evidence]
    assert meta == [(0.31, False), (None, True), (0.93, True)]      # no rerank score -> None, never an RRF number
    assert result.evidence[2].title == "SATP: Maoist killed in Chhattisgarh"
    assert result.evidence[2].url == "https://www.satp.org/terrorism-update/terrorism_update-7"
    assert result.metrics["satp_evidence_count"] == 1
    assert calls[0]["index"] == "satp-v1"


def test_satp_failure_keeps_news_silently(monkeypatch):
    adapter, _ = _adapter(monkeypatch, RuntimeError("opensearch down"))
    result = asyncio.run(adapter.retrieve(PLAN, _context(), RequestBudget(timeout_seconds=10, reserve_seconds=1)))
    assert [e.native_id for e in result.evidence] == ["scraped_articles:1", "scraped_articles_trusted:2"]
    assert not any("SATP" in item for item in result.limitations)     # never shown to the user
    assert result.metrics["satp_failed"] is True


def test_satp_lane_can_be_switched_off(monkeypatch):
    monkeypatch.setenv("UNIFIED_CHAT_SATP_ENABLED", "false")
    adapter, calls = _adapter(monkeypatch, [])
    result = asyncio.run(adapter.retrieve(PLAN, _context(), RequestBudget(timeout_seconds=10, reserve_seconds=1)))
    assert calls == [] and "satp_evidence_count" in result.metrics


def test_fetch_items_rereads_satp_and_news_ids_in_order():
    from unified_chat.adapters import news

    backend = FakeBackend([_doc("incident-5", "2026-10-24", title=None)])
    pack = _news_pack()
    backend.mget_chunks = lambda ids: [c.hit for c in pack.chunks if c.hit.doc_id in ids]
    pipeline = SimpleNamespace(retrieval=SimpleNamespace(backend=backend, profile=SimpleNamespace(grain="article")))
    adapter = news.NewsAdapter(pipeline_getter=lambda: pipeline, scheduler=_Inline())
    items = asyncio.run(adapter.fetch_items(["satp:incident-5", "scraped_articles:1", "satp:bad id"], _context()))

    assert [i.native_id for i in items] == ["satp:incident-5", "scraped_articles:1"]
    assert items[0].metadata["trusted"] is True and items[0].title == "SATP terrorism update (India, 2026-10-24)"
    assert ("satp-v1/_mget?_source_excludes=embedding,table_content", {"ids": ["incident-5"]}) in backend.bodies
