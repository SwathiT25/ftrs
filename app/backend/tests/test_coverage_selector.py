"""Focused offline tests for the T50 coverage-aware evidence selector.

Covers: mandatory-branch coverage pass, corroboration pass for CRITICAL
branches, marginal-utility ranking, additive (not multiplicative) trusted
utility, per-domain diversity cap, provenance (subquery_ids) merging on
duplicate articles, deterministic tie-breaking, and the unchanged
max_articles_total=20 cap.
"""

from __future__ import annotations

import os
import sys
from dataclasses import replace

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from rag_pipeline_updated.contracts import AnalysisBranch, QueryPlan, Subquery
from rag_pipeline_updated.coverage import (
    CoverageAwareSelector,
    CoverageEvaluator,
    SelectionPolicy,
    _utility,
)
from rag_pipeline_updated.retrieval import RetrievalCandidate, SearchHit, SubqueryRetrieval


def _sq(subquery_id: str) -> Subquery:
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


def _hit(doc_id: str, domain: str = "example.com") -> SearchHit:
    return SearchHit(
        doc_id=doc_id,
        article_id=doc_id,
        sourceurl=f"http://{domain}/{doc_id}",
        content_hash=f"hash-{doc_id}",
        source_domain=domain,
        heading=f"Article {doc_id}",
        chunk_text=f"Content for {doc_id}",
        score=1.0,
        source={},
    )


def _candidate(
    doc_id: str,
    subquery_id: str,
    *,
    domain: str = "example.com",
    score: float = 1.0,
    trusted: bool = False,
) -> RetrievalCandidate:
    return RetrievalCandidate(
        hit=_hit(doc_id, domain),
        bm25_rank=1,
        vector_rank=None,
        rrf_score=score,
        subquery_ids=(subquery_id,),
        from_trusted_channel=trusted,
    )


def _plan(branches: tuple[AnalysisBranch, ...]) -> QueryPlan:
    return QueryPlan(
        original_query="Test",
        normalized_query="test",
        as_of="2026-01-01",
        query_type=("analysis",),
        interpreted_objective={},
        ambiguities=(),
        time_scope={"as_of": "2026-01-01"},
        principal_actors=(),
        secondary_actors=(),
        lens_allocation=(),
        india_relevance=type("IR", (), {"level": 3, "reason": "t", "treatment": "t"})(),
        central_scenario=type(
            "CS",
            (),
            {
                "core_event_or_relationship": "test",
                "direct_effects": (),
                "reciprocal_effects": (),
                "key_mechanisms": (),
                "uncertainties": (),
            },
        )(),
        analysis_branches=branches,
        scenario_matrix=(),
        critical_facts_to_establish=(),
        competing_interpretations_to_test=(),
        future_indicators=(),
        suggested_retrieval_order=tuple(
            sq.id for branch in branches for sq in branch.subqueries
        ),
    )


def _result(subquery_id: str, candidates: tuple[RetrievalCandidate, ...]) -> SubqueryRetrieval:
    return SubqueryRetrieval(
        subquery_id=subquery_id,
        candidates=candidates,
        bm25_count=len(candidates),
        vector_count=0,
        fused_count=len(candidates),
        degradations=(),
    )


class TestMandatoryBranchCoverage:
    def test_every_branch_gets_its_best_candidate(self):
        sq_a, sq_b = _sq("a"), _sq("b")
        branch_a = AnalysisBranch(branch="branch_a", importance="MEDIUM", subqueries=(sq_a,))
        branch_b = AnalysisBranch(branch="branch_b", importance="MEDIUM", subqueries=(sq_b,))
        plan = _plan((branch_a, branch_b))
        results = (
            _result("a", (_candidate("a1", "a", domain="dom-a.com", score=0.9),)),
            _result("b", (_candidate("b1", "b", domain="dom-b.com", score=0.1),)),
        )
        selected = CoverageAwareSelector().select_global_evidence(
            results, plan, limit=20, max_per_source_domain=25
        )
        doc_ids = {c.hit.doc_id for c in selected}
        assert "a1" in doc_ids and "b1" in doc_ids

    def test_uncovered_branch_when_no_candidates_exist(self):
        sq_a, sq_b = _sq("a"), _sq("b")
        branch_a = AnalysisBranch(branch="branch_a", importance="MEDIUM", subqueries=(sq_a,))
        branch_b = AnalysisBranch(branch="branch_b", importance="MEDIUM", subqueries=(sq_b,))
        plan = _plan((branch_a, branch_b))
        results = (_result("a", (_candidate("a1", "a"),)), _result("b", ()))
        selector = CoverageAwareSelector()
        selected = selector.select_global_evidence(
            results, plan, limit=20, max_per_source_domain=25
        )
        report = CoverageEvaluator(plan).report(selected)
        assert report.covered_branch_ids == ("branch_a",)
        assert report.uncovered_branch_ids == ("branch_b",)


class TestCorroborationPass:
    def test_critical_branch_gets_second_independent_source(self):
        sq_a = _sq("a")
        branch = AnalysisBranch(branch="critical", importance="CRITICAL", subqueries=(sq_a,))
        plan = _plan((branch,))
        results = (
            _result(
                "a",
                (
                    _candidate("a1", "a", domain="dom-a.com", score=0.9),
                    _candidate("a2", "a", domain="dom-b.com", score=0.8),
                ),
            ),
        )
        selected = CoverageAwareSelector().select_global_evidence(
            results, plan, limit=20, max_per_source_domain=25
        )
        doc_ids = {c.hit.doc_id for c in selected}
        assert {"a1", "a2"}.issubset(doc_ids)

    def test_non_critical_branch_is_not_corroborated(self):
        sq_a = _sq("a")
        branch = AnalysisBranch(branch="medium", importance="MEDIUM", subqueries=(sq_a,))
        plan = _plan((branch,))
        results = (
            _result(
                "a",
                (
                    _candidate("a1", "a", domain="dom-a.com", score=0.9),
                    _candidate("a2", "a", domain="dom-b.com", score=0.1),
                ),
            ),
        )
        # limit=1 forces pass-1-only selection; a2 should not be forced in by
        # corroboration since the branch is not CRITICAL.
        selected = CoverageAwareSelector().select_global_evidence(
            results, plan, limit=1, max_per_source_domain=25
        )
        assert [c.hit.doc_id for c in selected] == ["a1"]


class TestTrustedUtilityIsAdditive:
    def test_strong_relevance_beats_weak_trusted_candidate(self):
        sq_a = _sq("a")
        branch = AnalysisBranch(branch="b", importance="MEDIUM", subqueries=(sq_a,))
        plan = _plan((branch,))
        # A weak trusted candidate should not outrank a much stronger
        # non-trusted one -- this is the exact trusted-membership override
        # failure mode
        # T50 removes. Default trusted_weight=0.15 << the 0.8 score gap.
        weak_trusted = _candidate("weak", "a", domain="dom-a.com", score=0.05, trusted=True)
        strong = _candidate("strong", "a", domain="dom-b.com", score=0.9, trusted=False)
        results = (_result("a", (strong, weak_trusted)),)
        selected = CoverageAwareSelector().select_global_evidence(
            results, plan, limit=1, max_per_source_domain=25
        )
        assert selected[0].hit.doc_id == "strong"

    def test_trusted_weight_breaks_a_near_tie(self):
        sq_a = _sq("a")
        branch = AnalysisBranch(branch="b", importance="MEDIUM", subqueries=(sq_a,))
        plan = _plan((branch,))
        trusted = _candidate("trusted", "a", domain="dom-a.com", score=0.50, trusted=True)
        untrusted = _candidate("untrusted", "a", domain="dom-b.com", score=0.55, trusted=False)
        results = (_result("a", (untrusted, trusted)),)
        policy = SelectionPolicy(trusted_weight=0.15, coverage_weight=0.0, corroboration_weight=0.0)
        selected = CoverageAwareSelector(policy).select_global_evidence(
            results, plan, limit=1, max_per_source_domain=25
        )
        # 0.50 + 0.15 = 0.65 > 0.55: trusted wins despite the lower raw score.
        assert selected[0].hit.doc_id == "trusted"


class TestDomainDiversityCap:
    def test_max_per_source_domain_is_enforced(self):
        sq_a = _sq("a")
        branch = AnalysisBranch(branch="b", importance="MEDIUM", subqueries=(sq_a,))
        plan = _plan((branch,))
        candidates = tuple(
            _candidate(f"a{i}", "a", domain="same.com", score=1.0 - i * 0.01) for i in range(5)
        )
        results = (_result("a", candidates),)
        selected = CoverageAwareSelector().select_global_evidence(
            results, plan, limit=20, max_per_source_domain=2
        )
        assert len(selected) == 2

    def test_mandatory_coverage_overrides_domain_cap_across_branches(self):
        """T50 review #048 finding 1: mandatory branch coverage takes
        precedence over max_per_source_domain in pass 1. Two branches whose
        only candidates share an already-capped domain must both still be
        covered -- the earlier behavior (this test's pre-fix name/assertion)
        silently left the later branch uncovered instead.
        """
        sq_a, sq_b = _sq("a"), _sq("b")
        branch_a = AnalysisBranch(branch="branch_a", importance="MEDIUM", subqueries=(sq_a,))
        branch_b = AnalysisBranch(branch="branch_b", importance="MEDIUM", subqueries=(sq_b,))
        plan = _plan((branch_a, branch_b))
        results = (
            _result("a", (_candidate("a1", "a", domain="same.com", score=0.9),)),
            _result("b", (_candidate("b1", "b", domain="same.com", score=0.8),)),
        )
        selected = CoverageAwareSelector().select_global_evidence(
            results, plan, limit=20, max_per_source_domain=1
        )
        assert {c.hit.doc_id for c in selected} == {"a1", "b1"}
        report = CoverageEvaluator(plan).report(selected)
        assert report.uncovered_branch_ids == ()

    def test_domain_cap_still_applies_once_mandatory_coverage_is_satisfied(self):
        """The domain cap is only bypassed for pass 1's mandatory pick per
        branch -- an extra, non-mandatory same-domain candidate belonging to
        an already-covered branch is still excluded by the cap in pass 3.
        """
        sq_a, sq_b = _sq("a"), _sq("b")
        branch_a = AnalysisBranch(branch="branch_a", importance="MEDIUM", subqueries=(sq_a,))
        branch_b = AnalysisBranch(branch="branch_b", importance="MEDIUM", subqueries=(sq_b,))
        plan = _plan((branch_a, branch_b))
        cand_a1 = _candidate("a1", "a", domain="same.com", score=0.9)
        cand_a2 = _candidate("a2", "a", domain="same.com", score=0.5)
        cand_b1 = _candidate("b1", "b", domain="same.com", score=0.8)
        results = (_result("a", (cand_a1, cand_a2)), _result("b", (cand_b1,)))
        selected = CoverageAwareSelector().select_global_evidence(
            results, plan, limit=20, max_per_source_domain=1
        )
        # Pass 1 takes a1 (branch_a) and b1 (branch_b, cap bypassed for
        # mandatory coverage); pass 3 then excludes a2 -- same domain, cap
        # already reached, and not needed for any uncovered branch.
        assert [c.hit.doc_id for c in selected] == ["a1", "b1"]


class TestProvenanceMerging:
    def test_duplicate_article_across_subqueries_merges_subquery_ids(self):
        sq_a, sq_b = _sq("a"), _sq("b")
        branch = AnalysisBranch(branch="b", importance="MEDIUM", subqueries=(sq_a, sq_b))
        plan = _plan((branch,))
        shared_hit = _hit("shared")
        cand_a = RetrievalCandidate(
            hit=shared_hit, bm25_rank=1, vector_rank=None, rrf_score=0.5, subquery_ids=("a",)
        )
        cand_b = RetrievalCandidate(
            hit=shared_hit, bm25_rank=1, vector_rank=None, rrf_score=0.9, subquery_ids=("b",)
        )
        results = (_result("a", (cand_a,)), _result("b", (cand_b,)))
        selected = CoverageAwareSelector().select_global_evidence(
            results, plan, limit=20, max_per_source_domain=25
        )
        assert len(selected) == 1
        merged = selected[0]
        assert set(merged.subquery_ids) == {"a", "b"}
        # The higher-scoring (rerank/rrf) side of the duplicate wins as the
        # representative for utility/domain purposes.
        assert merged.effective_score == 0.9

    def test_from_trusted_channel_survives_merge(self):
        sq_a, sq_b = _sq("a"), _sq("b")
        branch = AnalysisBranch(branch="b", importance="MEDIUM", subqueries=(sq_a, sq_b))
        plan = _plan((branch,))
        shared_hit = _hit("shared")
        untrusted_higher = RetrievalCandidate(
            hit=shared_hit,
            bm25_rank=1,
            vector_rank=None,
            rrf_score=0.9,
            subquery_ids=("a",),
            from_trusted_channel=False,
        )
        trusted_lower = RetrievalCandidate(
            hit=shared_hit,
            bm25_rank=1,
            vector_rank=None,
            rrf_score=0.1,
            subquery_ids=("b",),
            from_trusted_channel=True,
        )
        results = (_result("a", (untrusted_higher,)), _result("b", (trusted_lower,)))
        selected = CoverageAwareSelector().select_global_evidence(
            results, plan, limit=20, max_per_source_domain=25
        )
        # T50 review #044 finding 3: from_trusted_channel is OR-ed across
        # duplicates, so a lower-scoring trusted duplicate's trusted status
        # survives even though the higher-scoring untrusted side wins as the
        # scoring/subquery_ids representative.
        assert selected[0].from_trusted_channel is True
        assert selected[0].effective_score == 0.9


class TestDeterministicTieBreak:
    def test_equal_utility_ties_break_on_relevance_then_doc_id(self):
        sq_a = _sq("a")
        branch = AnalysisBranch(branch="b", importance="MEDIUM", subqueries=(sq_a,))
        plan = _plan((branch,))
        # Identical scores, different domains (no dup penalty), different
        # doc_ids -- utility and relevance tie exactly, so doc_id ordering
        # must decide, and must be stable across input order.
        cand_z = _candidate("zzz", "a", domain="dom-z.com", score=0.5)
        cand_a = _candidate("aaa", "a", domain="dom-a.com", score=0.5)
        results_1 = (_result("a", (cand_z, cand_a)),)
        results_2 = (_result("a", (cand_a, cand_z)),)
        selected_1 = CoverageAwareSelector().select_global_evidence(
            results_1, plan, limit=1, max_per_source_domain=25
        )
        selected_2 = CoverageAwareSelector().select_global_evidence(
            results_2, plan, limit=1, max_per_source_domain=25
        )
        assert selected_1[0].hit.doc_id == "aaa"
        assert selected_2[0].hit.doc_id == "aaa"


class TestMaxArticlesTotalUnchanged:
    def test_selection_never_exceeds_limit_of_20(self):
        sq_a = _sq("a")
        branch = AnalysisBranch(branch="b", importance="MEDIUM", subqueries=(sq_a,))
        plan = _plan((branch,))
        candidates = tuple(
            _candidate(f"a{i}", "a", domain=f"dom{i}.com", score=1.0 - i * 0.001)
            for i in range(30)
        )
        results = (_result("a", candidates),)
        selected = CoverageAwareSelector().select_global_evidence(
            results, plan, limit=20, max_per_source_domain=25
        )
        assert len(selected) == 20

    def test_fewer_candidates_than_limit_selects_all(self):
        sq_a = _sq("a")
        branch = AnalysisBranch(branch="b", importance="MEDIUM", subqueries=(sq_a,))
        plan = _plan((branch,))
        candidates = tuple(
            _candidate(f"a{i}", "a", domain=f"dom{i}.com", score=1.0 - i * 0.01) for i in range(5)
        )
        results = (_result("a", candidates),)
        selected = CoverageAwareSelector().select_global_evidence(
            results, plan, limit=20, max_per_source_domain=25
        )
        assert len(selected) == 5


class TestRetrievalConfigValidation:
    def test_negative_selection_weight_rejected(self):
        from rag_pipeline_updated.retrieval import RetrievalConfig
        import pytest

        with pytest.raises(ValueError):
            RetrievalConfig(selection_trusted_weight=-0.1)

    def test_default_max_articles_total_is_20(self):
        from rag_pipeline_updated.retrieval import RetrievalConfig

        assert RetrievalConfig().max_articles_total == 20


def _hit_with_table(doc_id: str, source_table: str, *, domain: str = "example.com") -> SearchHit:
    return SearchHit(
        doc_id=doc_id,
        article_id=doc_id,
        sourceurl=f"http://{domain}/{doc_id}",
        content_hash=f"hash-{doc_id}",
        source_domain=domain,
        heading=f"Article {doc_id}",
        chunk_text=f"Content for {doc_id}",
        score=1.0,
        source={},
        source_table=source_table,
    )


class TestReview044Regressions:
    """One test per review #044 (finding 1/4/5/6) fixed in this pass.

    Finding 2 (legacy trusted score contribution) is regression-tested in
    ``test_trusted_bm25.py::TestTrustedMembershipMerge``; finding 3 (OR-merge of
    from_trusted_channel) is regression-tested by
    ``TestProvenanceMerging::test_from_trusted_channel_survives_merge`` above.
    """

    def test_finding1_multi_branch_article_covers_both_branches(self):
        # One merged candidate belongs to two branches (its subquery_ids
        # union spans both). Before the fix, CoverageEvaluator.branch_for()
        # returned only the first-matched branch, so the report would show
        # one of the two branches as falsely uncovered even though the
        # selected article legitimately covers both.
        sq_a, sq_b = _sq("a"), _sq("b")
        branch_a = AnalysisBranch(branch="branch_a", importance="MEDIUM", subqueries=(sq_a,))
        branch_b = AnalysisBranch(branch="branch_b", importance="MEDIUM", subqueries=(sq_b,))
        plan = _plan((branch_a, branch_b))
        shared_hit = _hit("shared")
        cand_a = RetrievalCandidate(
            hit=shared_hit, bm25_rank=1, vector_rank=None, rrf_score=0.9, subquery_ids=("a",)
        )
        cand_b = RetrievalCandidate(
            hit=shared_hit, bm25_rank=1, vector_rank=None, rrf_score=0.8, subquery_ids=("b",)
        )
        results = (_result("a", (cand_a,)), _result("b", (cand_b,)))
        selected = CoverageAwareSelector().select_global_evidence(
            results, plan, limit=20, max_per_source_domain=25
        )
        assert len(selected) == 1
        report = CoverageEvaluator(plan).report(selected)
        assert report.covered_branch_ids == ("branch_a", "branch_b")
        assert report.uncovered_branch_ids == ()

    def test_finding4_corroboration_rejects_unknown_domain(self):
        # A second CRITICAL-branch candidate with no source_domain must not
        # count as "independent" just because _domain()'s "" sentinel isn't
        # equal to the first candidate's known domain.
        sq_a = _sq("a")
        branch = AnalysisBranch(branch="critical", importance="CRITICAL", subqueries=(sq_a,))
        plan = _plan((branch,))
        known_domain = _candidate("a1", "a", domain="dom-a.com", score=0.9)
        no_domain = RetrievalCandidate(
            hit=SearchHit(
                doc_id="a2",
                article_id="a2",
                sourceurl="http://unknown/a2",
                content_hash="hash-a2",
                source_domain=None,
                heading="Article a2",
                chunk_text="Content for a2",
                score=1.0,
                source={},
            ),
            bm25_rank=1,
            vector_rank=None,
            rrf_score=0.8,
            subquery_ids=("a",),
        )
        results = (_result("a", (known_domain, no_domain)),)
        # limit=1 isolates pass 2 (corroboration): with a higher limit, pass
        # 3's marginal-utility fill would legitimately pick up "a2" too,
        # which would mask whether pass 2 itself wrongly treated it as an
        # independent corroborating source.
        selected = CoverageAwareSelector().select_global_evidence(
            results, plan, limit=1, max_per_source_domain=25
        )
        assert [c.hit.doc_id for c in selected] == ["a1"]

    def test_finding5_duplicate_merge_winner_is_order_independent(self):
        # Two duplicates (same document identity) with EQUAL effective_score
        # but different doc_id/domain: the merge winner must not depend on
        # which one appears first in the results sequence.
        sq_a, sq_b = _sq("a"), _sq("b")
        branch = AnalysisBranch(branch="b", importance="MEDIUM", subqueries=(sq_a, sq_b))
        plan = _plan((branch,))
        hit_z = SearchHit(
            doc_id="zzz", article_id="shared", sourceurl="http://example.com/shared",
            content_hash="hash-shared", source_domain="example.com", heading="H",
            chunk_text="C", score=1.0, source={},
        )
        hit_a = SearchHit(
            doc_id="aaa", article_id="shared", sourceurl="http://example.com/shared",
            content_hash="hash-shared", source_domain="example.com", heading="H",
            chunk_text="C", score=1.0, source={},
        )
        cand_z = RetrievalCandidate(hit=hit_z, bm25_rank=1, vector_rank=None, rrf_score=0.5, subquery_ids=("a",))
        cand_a = RetrievalCandidate(hit=hit_a, bm25_rank=1, vector_rank=None, rrf_score=0.5, subquery_ids=("b",))
        selected_1 = CoverageAwareSelector().select_global_evidence(
            (_result("a", (cand_z,)), _result("b", (cand_a,))), plan, limit=20, max_per_source_domain=25
        )
        selected_2 = CoverageAwareSelector().select_global_evidence(
            (_result("b", (cand_a,)), _result("a", (cand_z,))), plan, limit=20, max_per_source_domain=25
        )
        assert len(selected_1) == 1 and len(selected_2) == 1
        assert selected_1[0].hit.doc_id == selected_2[0].hit.doc_id == "aaa"

    def test_finding6_dedup_by_document_identity_not_article_key(self):
        # Same URL/content_hash (article_key) but different source_table --
        # a trusted-index row and a normal-index row that happen to share a
        # URL/content fingerprint are two different documents and must NOT
        # be collapsed into one, or the trusted one's identity is lost.
        sq_a = _sq("a")
        branch = AnalysisBranch(branch="b", importance="MEDIUM", subqueries=(sq_a,))
        plan = _plan((branch,))
        normal_hit = SearchHit(
            doc_id="normal-1", article_id=1, sourceurl="http://example.com/x",
            content_hash="samehash", source_domain="example.com", heading="H",
            chunk_text="C", score=1.0, source={}, source_table="scraped_articles",
        )
        trusted_hit = SearchHit(
            doc_id="trusted-1", article_id=1, sourceurl="http://example.com/x",
            content_hash="samehash", source_domain="example.com", heading="H",
            chunk_text="C", score=1.0, source={}, source_table="scraped_articles_trusted",
        )
        cand_normal = RetrievalCandidate(
            hit=normal_hit, bm25_rank=1, vector_rank=None, rrf_score=0.5, subquery_ids=("a",)
        )
        cand_trusted = RetrievalCandidate(
            hit=trusted_hit, bm25_rank=1, vector_rank=None, rrf_score=0.4, subquery_ids=("a",),
            from_trusted_channel=True,
        )
        results = (_result("a", (cand_normal, cand_trusted)),)
        selected = CoverageAwareSelector().select_global_evidence(
            results, plan, limit=20, max_per_source_domain=25
        )
        assert {c.hit.doc_id for c in selected} == {"normal-1", "trusted-1"}

    def test_finding6_same_table_and_article_id_still_merges_across_chunks(self):
        # Two different chunk-grain doc_ids (different chunk_id per row) of
        # the SAME article (same source_table + article_id) must still merge
        # into one selected document, same as before this fix.
        sq_a, sq_b = _sq("a"), _sq("b")
        branch = AnalysisBranch(branch="b", importance="MEDIUM", subqueries=(sq_a, sq_b))
        plan = _plan((branch,))
        chunk_0 = _hit_with_table("article-1-chunk-0", "scraped_articles")
        chunk_1 = _hit_with_table("article-1-chunk-1", "scraped_articles")
        # Both chunks share article_id via _hit_with_table's doc_id-as-article_id
        # default -- force them to the same article_id explicitly instead.
        chunk_0 = replace(chunk_0, article_id=1)
        chunk_1 = replace(chunk_1, article_id=1)
        cand_0 = RetrievalCandidate(hit=chunk_0, bm25_rank=1, vector_rank=None, rrf_score=0.5, subquery_ids=("a",))
        cand_1 = RetrievalCandidate(hit=chunk_1, bm25_rank=1, vector_rank=None, rrf_score=0.6, subquery_ids=("b",))
        results = (_result("a", (cand_0,)), _result("b", (cand_1,)))
        selected = CoverageAwareSelector().select_global_evidence(
            results, plan, limit=20, max_per_source_domain=25
        )
        assert len(selected) == 1
        assert set(selected[0].subquery_ids) == {"a", "b"}


class TestReview045Regressions:
    """One test per review #045 finding 3 (findings 1/2 live in
    ``test_trusted_bm25.py``'s new ``TestReview045MergeTrustedRankingRegressions``
    and ``TestReview045DiversifyByDocumentIdentity`` classes).
    """

    def test_finding3_whitespace_only_domain_rejected_as_corroboration(self):
        # A source_domain of all-whitespace must not count as an
        # "independent" second domain for CRITICAL-branch corroboration --
        # casefold() alone leaves "   " truthy.
        sq_a = _sq("a")
        branch = AnalysisBranch(branch="critical", importance="CRITICAL", subqueries=(sq_a,))
        plan = _plan((branch,))
        known_domain = _candidate("a1", "a", domain="dom-a.com", score=0.9)
        whitespace_domain = RetrievalCandidate(
            hit=SearchHit(
                doc_id="a2",
                article_id="a2",
                sourceurl="http://unknown/a2",
                content_hash="hash-a2",
                source_domain="   ",
                heading="Article a2",
                chunk_text="Content for a2",
                score=1.0,
                source={},
            ),
            bm25_rank=1,
            vector_rank=None,
            rrf_score=0.8,
            subquery_ids=("a",),
        )
        results = (_result("a", (known_domain, whitespace_domain)),)
        # limit=1 isolates pass 2 (corroboration), same rationale as
        # test_finding4_corroboration_rejects_unknown_domain above.
        selected = CoverageAwareSelector().select_global_evidence(
            results, plan, limit=1, max_per_source_domain=25
        )
        assert [c.hit.doc_id for c in selected] == ["a1"]

    def test_finding2_whitespace_domain_never_earns_corroboration_utility(self):
        # Pass 3's marginal-utility corroboration bonus (not just pass 2's
        # eligible-pool filter) must also reject an empty/whitespace domain.
        # Exercise _utility() directly (rather than through the full
        # selector) to isolate the corroboration term from the unrelated
        # duplication penalty, which also depends on domain and would
        # otherwise confound a full-selector comparison.
        sq_a = _sq("a")
        branch = AnalysisBranch(branch="b", importance="MEDIUM", subqueries=(sq_a,))
        plan = _plan((branch,))
        evaluator = CoverageEvaluator(plan)
        policy = SelectionPolicy()
        known_domain = _candidate("known", "a", domain="dom-a.com", score=0.9)
        already_selected = (known_domain,)

        whitespace_domain = RetrievalCandidate(
            hit=SearchHit(
                doc_id="ws", article_id="ws", sourceurl="http://unknown/ws",
                content_hash="hash-ws", source_domain="   ", heading="H",
                chunk_text="C", score=1.0, source={},
            ),
            bm25_rank=1, vector_rank=None, rrf_score=0.5, subquery_ids=("a",),
        )
        # A genuinely new, non-empty domain -- legitimately entitled to the
        # corroboration bonus, at the identical relevance score as "ws".
        new_real_domain = _candidate("real", "a", domain="dom-b.com", score=0.5)

        ws_utility = _utility(
            whitespace_domain, evaluator=evaluator, selected=already_selected, policy=policy, branch=branch
        )
        real_utility = _utility(
            new_real_domain, evaluator=evaluator, selected=already_selected, policy=policy, branch=branch
        )
        # Without the fix, "" is falsy-truthy-adjacent enough to also count
        # as "not in branch_domains", so ws_utility would equal real_utility
        # (both getting corroboration_weight) despite ws having no
        # identifiable independent source at all.
        assert ws_utility == pytest.approx(0.5)
        assert real_utility == pytest.approx(0.5 + policy.corroboration_weight)
        assert real_utility > ws_utility

    def test_finding2_report_requires_two_distinct_domains_for_corroboration(self):
        # CoverageReport.corroborated_branch_ids must require >=2 DISTINCT
        # non-empty domains, not just >=2 selected candidates -- two
        # same-domain hits (or one with an empty domain) are not
        # independent corroboration.
        sq_a = _sq("a")
        branch = AnalysisBranch(branch="critical", importance="CRITICAL", subqueries=(sq_a,))
        plan = _plan((branch,))
        same_domain_1 = RetrievalCandidate(
            hit=_hit("d1", domain="dom-a.com"), bm25_rank=1, vector_rank=None,
            rrf_score=0.9, subquery_ids=("a",),
        )
        same_domain_2 = RetrievalCandidate(
            hit=_hit("d2", domain="dom-a.com"), bm25_rank=1, vector_rank=None,
            rrf_score=0.8, subquery_ids=("a",),
        )
        whitespace_domain = RetrievalCandidate(
            hit=SearchHit(
                doc_id="d3", article_id="d3", sourceurl="http://unknown/d3",
                content_hash="hash-d3", source_domain="   ", heading="H",
                chunk_text="C", score=1.0, source={},
            ),
            bm25_rank=1, vector_rank=None, rrf_score=0.85, subquery_ids=("a",),
        )
        selected = (same_domain_1, same_domain_2, whitespace_domain)
        report = CoverageEvaluator(plan).report(selected)
        assert report.covered_branch_ids == ("critical",)
        assert report.corroborated_branch_ids == ()


def _legacy_rrf_only_merge(
    results,
    *,
    max_articles_total: int,
    max_per_source_domain: int,
):
    """Frozen reconstruction of the pre-T50 ``retrieval._merge_global_seeds``
    (T50 review #046 finding 3's required offline golden/replay comparison).

    Round-robins across subqueries by rank depth (one candidate per subquery
    per pass), deduping on ``SearchHit.article_key``
    (``sourceurl``/``content_hash``), capped at ``max_articles_total`` with a
    global per-domain cap -- exactly the pre-T50 behavior this ticket
    replaced. This is a frozen copy for comparison purposes only; the live
    selector is ``coverage.CoverageAwareSelector`` and production code never
    calls this function.
    """
    selected: list[RetrievalCandidate] = []
    article_to_index: dict[tuple[str, str], int] = {}
    domain_counts: dict[str, int] = {}
    max_len = max((len(r.candidates) for r in results), default=0)
    for depth in range(max_len):
        for result in results:
            if depth >= len(result.candidates):
                continue
            candidate = result.candidates[depth]
            key = candidate.hit.article_key
            existing_index = article_to_index.get(key)
            if existing_index is not None:
                existing = selected[existing_index]
                combined_ids = tuple(dict.fromkeys((*existing.subquery_ids, *candidate.subquery_ids)))
                selected[existing_index] = replace(existing, subquery_ids=combined_ids)
                continue
            if len(selected) >= max_articles_total:
                continue
            domain = (candidate.hit.source_domain or "").casefold()
            if domain and domain_counts.get(domain, 0) >= max_per_source_domain:
                continue
            article_to_index[key] = len(selected)
            selected.append(candidate)
            if domain:
                domain_counts[domain] = domain_counts.get(domain, 0) + 1
    return selected


class TestReview046GoldenReplayComparison:
    """T50 review #046 finding 3: DONE WHEN requires mandatory-branch
    coverage and domain diversity to be measured as non-inferior to the
    pre-T50 RRF-only global merge (plan.md's T50 entry). This is a
    deterministic, offline, hand-built replay workload -- no live/golden
    production data is available or claimed here.
    """

    def test_coverage_aware_is_non_inferior_to_legacy_rrf_merge(self):
        # Branch A has three subqueries; branch B has one. Round-robin depth
        # order visits ALL of branch A's subqueries before branch B's single
        # subquery even gets a turn, so a small article cap can starve
        # branch B entirely under the legacy merge despite it having a good
        # candidate available -- exactly the coverage gap T50 exists to fix.
        sq_a1, sq_a2, sq_a3, sq_b1 = _sq("a1"), _sq("a2"), _sq("a3"), _sq("b1")
        branch_a = AnalysisBranch(branch="branch_a", importance="MEDIUM", subqueries=(sq_a1, sq_a2, sq_a3))
        branch_b = AnalysisBranch(branch="branch_b", importance="MEDIUM", subqueries=(sq_b1,))
        plan = _plan((branch_a, branch_b))

        cand_a1 = _candidate("a1-doc", "a1", domain="dom-a1.com", score=0.9)
        cand_a2 = _candidate("a2-doc", "a2", domain="dom-a2.com", score=0.8)
        cand_a3 = _candidate("a3-doc", "a3", domain="dom-a3.com", score=0.7)
        cand_b1 = _candidate("b1-doc", "b1", domain="dom-b1.com", score=0.6)
        results = (
            _result("a1", (cand_a1,)),
            _result("a2", (cand_a2,)),
            _result("a3", (cand_a3,)),
            _result("b1", (cand_b1,)),
        )

        limit = 3
        max_per_source_domain = 25

        legacy = _legacy_rrf_only_merge(
            results, max_articles_total=limit, max_per_source_domain=max_per_source_domain
        )
        coverage_aware = CoverageAwareSelector().select_global_evidence(
            results, plan, limit=limit, max_per_source_domain=max_per_source_domain
        )

        evaluator = CoverageEvaluator(plan)
        legacy_report = evaluator.report(legacy)
        coverage_report = evaluator.report(coverage_aware)

        # Legacy: branch A's three depth-0 candidates fill the cap before
        # branch B's single candidate is ever considered.
        assert legacy_report.uncovered_branch_ids == ("branch_b",)
        # CoverageAwareSelector's pass 1 evaluates one candidate per BRANCH
        # (not per subquery) before filling remaining slots, so branch B is
        # covered despite branch A's subquery-count advantage.
        assert coverage_report.uncovered_branch_ids == ()
        assert set(coverage_report.covered_branch_ids) >= set(legacy_report.covered_branch_ids)

        # Domain diversity: non-inferior distinct-domain count at equal
        # selection size (both selections fill the same cap).
        assert len(legacy) == len(coverage_aware) == limit
        legacy_domains = {c.hit.source_domain for c in legacy}
        coverage_domains = {c.hit.source_domain for c in coverage_aware}
        assert len(coverage_domains) >= len(legacy_domains)

        # max_articles_total stays 20 by default; this replay uses a smaller
        # limit only to keep the fixture small -- the unchanged default is
        # asserted directly by
        # TestRetrievalConfigValidation::test_default_max_articles_total_is_20.
        from rag_pipeline_updated.retrieval import RetrievalConfig
        assert RetrievalConfig().max_articles_total == 20

    def test_coverage_aware_is_non_inferior_to_legacy_rrf_merge_at_rollout_cap(self):
        """T50 review #047 finding 2: the golden/replay comparison must
        actually run both selectors at the real ``max_articles_total=20``
        rollout cap, not just a small fixture-sized limit.

        Branch A has 21 subqueries (one depth-0 candidate each, on distinct
        domains); branch B has one. Round-robin depth order visits every one
        of branch A's 21 subqueries before branch B's single subquery gets a
        turn, so the legacy merge fills its entire 20-item cap from branch A
        alone and starves branch B -- the same coverage gap as the smaller
        fixture above, replayed at the actual rollout cap.

        T50 review #049 finding 1: subqueries "a1" and "a3" also each surface
        a second candidate for the SAME document ("dup-doc", same domain/
        content so both selectors dedupe it identically) -- one copy
        untrusted, one trusted -- so the limit=20 replay below actually
        exercises cross-subquery ``subquery_ids`` merging and an OR'd
        ``from_trusted_channel`` on a duplicate/overlapping document, not
        just single-subquery, always-untrusted candidates.
        """
        branch_a_subqueries = tuple(_sq(f"a{i}") for i in range(1, 22))
        sq_b1 = _sq("b1")
        branch_a = AnalysisBranch(branch="branch_a", importance="MEDIUM", subqueries=branch_a_subqueries)
        branch_b = AnalysisBranch(branch="branch_b", importance="MEDIUM", subqueries=(sq_b1,))
        plan = _plan((branch_a, branch_b))

        limit = 20
        max_per_source_domain = 25

        # Same document ("dup-doc"), surfaced by two different branch_a
        # subqueries: untrusted under "a1", trusted under "a3". Both
        # selectors must dedupe this to one entry with subquery_ids merged
        # from both contributing subqueries and from_trusted_channel OR'd.
        cand_dup_a1 = _candidate("dup-doc", "a1", domain="dom-dup.com", score=0.97, trusted=False)
        cand_dup_a3 = _candidate("dup-doc", "a3", domain="dom-dup.com", score=0.90, trusted=True)

        branch_a_results = []
        for i, sq in enumerate(branch_a_subqueries):
            own = _candidate(f"{sq.id}-doc", sq.id, domain=f"dom-{sq.id}.com", score=1.0 - i * 0.01)
            if sq.id == "a1":
                branch_a_results.append(_result(sq.id, (cand_dup_a1, own)))
            elif sq.id == "a3":
                branch_a_results.append(_result(sq.id, (cand_dup_a3, own)))
            else:
                branch_a_results.append(_result(sq.id, (own,)))
        branch_a_results = tuple(branch_a_results)
        cand_b1 = _candidate("b1-doc", "b1", domain="dom-b1.com", score=0.1)
        results = branch_a_results + (_result("b1", (cand_b1,)),)

        legacy = _legacy_rrf_only_merge(
            results, max_articles_total=limit, max_per_source_domain=max_per_source_domain
        )
        coverage_aware = CoverageAwareSelector().select_global_evidence(
            results, plan, limit=limit, max_per_source_domain=max_per_source_domain
        )

        evaluator = CoverageEvaluator(plan)
        legacy_report = evaluator.report(legacy)
        coverage_report = evaluator.report(coverage_aware)

        assert len(legacy) == len(coverage_aware) == limit
        # Legacy starves branch B at the real 20-item cap; coverage-aware does not.
        assert legacy_report.uncovered_branch_ids == ("branch_b",)
        assert coverage_report.uncovered_branch_ids == ()
        assert set(coverage_report.covered_branch_ids) >= set(legacy_report.covered_branch_ids)

        legacy_domains = {c.hit.source_domain for c in legacy}
        coverage_domains = {c.hit.source_domain for c in coverage_aware}
        assert len(coverage_domains) >= len(legacy_domains)

        # T50 review #049 finding 1: the coverage-aware selector must
        # actually merge "dup-doc"'s two subquery occurrences into one
        # entry, combining subquery_ids and OR-ing from_trusted_channel --
        # not just carry two separate single-subquery, untrusted entries.
        legacy_dup_doc = next(c for c in legacy if c.hit.doc_id == "dup-doc")
        assert set(legacy_dup_doc.subquery_ids) == {"a1", "a3"}
        # The frozen pre-T50 comparator has no trusted-channel provenance
        # field; its repeated output is still asserted below for stability.
        assert legacy_dup_doc.from_trusted_channel is False
        coverage_dup_doc = next(c for c in coverage_aware if c.hit.doc_id == "dup-doc")
        assert set(coverage_dup_doc.subquery_ids) == {"a1", "a3"}
        assert coverage_dup_doc.from_trusted_channel is True

        # T50 review #048 finding 6 (strengthened by #049 finding 1): repeat
        # both selections at the same limit=20 rollout cap and assert
        # identical ordered document identities plus merged provenance/
        # metadata (subquery_ids, from_trusted_channel) -- not just equal
        # coverage/domain/length -- now actually exercised by "dup-doc"'s
        # cross-subquery merge and trusted-overlap above.
        legacy_repeat = _legacy_rrf_only_merge(
            results, max_articles_total=limit, max_per_source_domain=max_per_source_domain
        )
        coverage_repeat = CoverageAwareSelector().select_global_evidence(
            results, plan, limit=limit, max_per_source_domain=max_per_source_domain
        )

        def _identity_and_provenance(candidates):
            return [
                (c.hit.doc_id, c.subquery_ids, c.from_trusted_channel) for c in candidates
            ]

        assert _identity_and_provenance(legacy) == _identity_and_provenance(legacy_repeat)
        assert _identity_and_provenance(coverage_aware) == _identity_and_provenance(coverage_repeat)
