"""T35 coverage: reranker input length cap (rerank_max_chars).

requirements.md (Track B): "Reranker input is length-capped so a full
untruncated article body cannot blow the reranker timeout." Article-grain
SearchHit.chunk_text carries a whole article body (unbounded length);
document_text = f"{heading}\n\n{chunk_text}" inherits that. _rerank_candidates
(retrieval.py) must cap what actually goes into the reranker.rerank(...) call
without ever mutating the candidate's hit -- downstream evidence rendering /
citation / synthesis needs the full untruncated text, a separate call path
with its own separate cap (EvidenceRenderConfig.max_chars_per_chunk).

This file proves, offline, with a fake reranker (mirrors
tests/test_index_grain_source_projection.py's "capture what was actually
sent" pattern, adapted from HTTP-body capture to captured call args):

1. A document_text longer than rerank_max_chars is truncated to exactly
   rerank_max_chars characters before being handed to reranker.rerank().
2. A document_text already under the cap is passed through byte-identical
   (the cap must not mangle short chunk-grain text, the overwhelmingly
   common case today).
3. The most important invariant: candidate.hit.chunk_text and
   candidate.hit.document_text are still full-length and unmodified after
   _rerank_candidates returns -- truncation is call-scoped only, never
   applied to the hit object itself.
4. RetrievalConfig.__post_init__ rejects a non-positive/non-integer
   rerank_max_chars the same way it rejects the other fields in the
   "positive integer" validation group (mirrors test_trusted_bm25.py's
   test_trusted_max_hits_must_be_positive_int).

Do not touch social pipeline, apply live services, or commit.
"""

from __future__ import annotations

import os
import sys

import pytest

_backend_dir = os.path.join(os.path.dirname(__file__), "..")
if _backend_dir not in sys.path:
    sys.path.insert(0, _backend_dir)

from rag_pipeline_updated.contracts import Subquery
from rag_pipeline_updated.retrieval import (
    RetrievalCandidate,
    RetrievalConfig,
    SearchHit,
    _rerank_candidates,
)


# ===================================================================== #
# Helpers
# ===================================================================== #


def _make_subquery(subquery_id: str = "sq1") -> Subquery:
    return Subquery(
        id=subquery_id,
        question=f"What about {subquery_id}?",
        semantic_query=f"semantic {subquery_id}",
        keyword_query=f"keyword {subquery_id}",
        entities_and_aliases=(),
        date_range="2024-01-01",
        metadata_filters={},
        priority="MEDIUM",
        dependencies=(),
        purpose="test",
        expected_evidence=(),
        relevance_to_original_query="relevant",
    )


def _hit(doc_id: str, chunk_text: str, heading: str = "") -> SearchHit:
    # heading="" makes document_text == chunk_text exactly, so the test can
    # control document_text length precisely via chunk_text alone.
    return SearchHit(
        doc_id=doc_id,
        chunk_id=doc_id,
        article_id=1,
        sourceurl=f"http://example.com/{doc_id}",
        content_hash=f"hash-{doc_id}",
        source_domain="example.com",
        heading=heading,
        chunk_text=chunk_text,
        score=1.0,
        source={},
    )


def _candidate(hit: SearchHit) -> RetrievalCandidate:
    return RetrievalCandidate(hit=hit, bm25_rank=1, vector_rank=1, rrf_score=1.0)


class _FakeReranker:
    """Captures exactly what was handed to .rerank(), never makes a real call."""

    def __init__(self) -> None:
        self.captured_query: str | None = None
        self.captured_documents: list[str] | None = None

    def rerank(self, query: str, documents: list[str]) -> list[float]:
        self.captured_query = query
        self.captured_documents = list(documents)
        return [float(len(documents) - i) for i in range(len(documents))]


# ===================================================================== #
# 1 + 2: truncation behaviour at the reranker call boundary
# ===================================================================== #


class TestRerankInputTruncation:
    def test_document_text_over_cap_is_truncated_to_exactly_cap_length(self):
        long_text = "A" * 10_000
        hit = _hit("doc-long", long_text)
        candidate = _candidate(hit)
        reranker = _FakeReranker()

        _rerank_candidates(
            _make_subquery(),
            [candidate],
            reranker,
            fail_open=True,
            rerank_max_chars=4000,
        )

        assert reranker.captured_documents is not None
        assert len(reranker.captured_documents) == 1
        sent = reranker.captured_documents[0]
        assert len(sent) == 4000
        assert sent == long_text[:4000]

    def test_document_text_under_cap_is_passed_through_unchanged(self):
        short_text = "Short chunk-grain paragraph, well under any cap."
        hit = _hit("doc-short", short_text)
        candidate = _candidate(hit)
        reranker = _FakeReranker()

        _rerank_candidates(
            _make_subquery(),
            [candidate],
            reranker,
            fail_open=True,
            rerank_max_chars=4000,
        )

        assert reranker.captured_documents == [short_text]
        assert len(reranker.captured_documents[0]) == len(short_text)

    def test_document_text_exactly_at_cap_is_unchanged(self):
        exact_text = "B" * 4000
        hit = _hit("doc-exact", exact_text)
        candidate = _candidate(hit)
        reranker = _FakeReranker()

        _rerank_candidates(
            _make_subquery(),
            [candidate],
            reranker,
            fail_open=True,
            rerank_max_chars=4000,
        )

        assert reranker.captured_documents == [exact_text]

    def test_multiple_candidates_each_capped_independently(self):
        hits = [
            _hit("doc-a", "A" * 100),
            _hit("doc-b", "B" * 9000),
            _hit("doc-c", "C" * 4000),
        ]
        candidates = [_candidate(h) for h in hits]
        reranker = _FakeReranker()

        _rerank_candidates(
            _make_subquery(),
            candidates,
            reranker,
            fail_open=True,
            rerank_max_chars=4000,
        )

        lengths = [len(text) for text in reranker.captured_documents]
        assert lengths == [100, 4000, 4000]


# ===================================================================== #
# 3: the invariant that actually matters -- hit objects stay untouched
# ===================================================================== #


class TestOriginalHitNeverMutated:
    def test_chunk_text_and_document_text_remain_full_length_after_rerank(self):
        long_text = "Z" * 10_000
        hit = _hit("doc-long", long_text)
        candidate = _candidate(hit)
        reranker = _FakeReranker()

        ranked, degradation, requested = _rerank_candidates(
            _make_subquery(),
            [candidate],
            reranker,
            fail_open=True,
            rerank_max_chars=4000,
        )

        assert requested is True
        assert degradation is None
        # The reranker saw a capped 4000-char string...
        assert len(reranker.captured_documents[0]) == 4000
        # ...but the original hit object -- both the surviving candidate
        # returned by _rerank_candidates and the pre-existing local
        # `candidate`/`hit` variables -- is still the full 10,000 chars.
        assert len(hit.chunk_text) == 10_000
        assert len(hit.document_text) == 10_000
        assert hit.chunk_text == long_text
        assert len(ranked) == 1
        assert len(ranked[0].hit.chunk_text) == 10_000
        assert ranked[0].hit.chunk_text == long_text
        assert len(ranked[0].hit.document_text) == 10_000
        # Identity, not just equality: truncation never touched the hit at
        # all -- the SearchHit instance flowing through is the same object.
        assert ranked[0].hit is hit


# ===================================================================== #
# 4: RetrievalConfig validation
# ===================================================================== #


class TestRerankMaxCharsConfigValidation:
    def test_default_is_1800(self):
        # [CORRECTED, 2026-08-06: was 4000, live-verified too large -- the
        # real reranker endpoint enforces a 512-token context length (not
        # BGE-M3's 8192-token embedding window), 400ing on every real
        # article-length candidate at 4000 chars. 1800 is confirmed safe by
        # direct bisection against real article content.]
        assert RetrievalConfig().rerank_max_chars == 1800

    def test_zero_rejected(self):
        with pytest.raises(ValueError, match="positive integer"):
            RetrievalConfig(rerank_max_chars=0)

    def test_negative_rejected(self):
        with pytest.raises(ValueError, match="positive integer"):
            RetrievalConfig(rerank_max_chars=-1)

    def test_bool_rejected(self):
        with pytest.raises(ValueError, match="positive integer"):
            RetrievalConfig(rerank_max_chars=True)

    def test_non_int_rejected(self):
        with pytest.raises(ValueError, match="positive integer"):
            RetrievalConfig(rerank_max_chars="4000")

    def test_positive_int_accepted(self):
        config = RetrievalConfig(rerank_max_chars=2500)
        assert config.rerank_max_chars == 2500
