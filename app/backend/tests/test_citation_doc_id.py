"""T33 coverage: doc_id as the citation key end to end.

Two things this file exists to prove:

1. Chunk-grain citation behaviour is BYTE-IDENTICAL after T33's chunk_id ->
   doc_id rename (retrieval.py's dedupe/RRF/trusted-membership handling, reasoning.py's
   normalize/parse/render, chat.py's marker extraction). No test file
   exercised reasoning.py's citation logic before this task, so this is the
   round-trip baseline T33's own plan clause ("a chunk-grain citation
   round-trip test is unchanged in behaviour") requires -- it did not
   previously exist to be "unchanged", so it is established here.
2. The same citation flow works at ARTICLE grain, where doc_id has no chunk
   suffix (``f"{source_table}-{article_id}"``, no ``-NNNN``) -- the first
   test coverage anywhere of the reasoning/citation path at article grain,
   including the ":37" repair-regex fix (now shape-driven, not chunk-format
   hardcoded).

Do not touch social pipeline, apply live services, or commit.
"""

from __future__ import annotations

import os
import sys

_backend_dir = os.path.join(os.path.dirname(__file__), "..")
if _backend_dir not in sys.path:
    sys.path.insert(0, _backend_dir)

import pytest

from rag_pipeline_updated.contracts import AnalysisBranch, QueryPlan, Subquery
from rag_pipeline_updated.retrieval import (
    EvidenceChunk,
    EvidencePack,
    RetrievalCandidate,
    SearchHit,
    _dedupe_by_doc_id,
    fuse_rankings,
)
from rag_pipeline_updated.reasoning import (
    AnswerDraft,
    Citation,
    ReasoningValidationError,
    _best_effort_synthesis_draft,
    normalize_citations,
    parse_answer_draft,
    render_cited_answer,
    render_evidence_payload,
)


def _load_linkify_citations():
    """Extract news_backend/routers/chat.py's _linkify_citations() (plus its
    module-level regex constant) via AST and exec it in an isolated
    namespace, rather than importing the module.

    Mirrors test_agent_fallbacks.py's _load_degradations_function() and
    exists for the exact same documented reason: several other test modules
    in this suite install a minimal fastapi stub into sys.modules['fastapi']
    that lacks APIRouter, so `from news_backend.routers.chat import
    _linkify_citations` fails with `ImportError: cannot import name
    'APIRouter'` whenever this test file runs after one of those
    (order-dependent). _linkify_citations only needs `re` and CitationOut (a
    plain pydantic model with no fastapi dependency) -- its type-hint-only
    imports (AnswerDraft/EvidencePack) are never evaluated at runtime because
    of `from __future__ import annotations` in chat.py, so they don't need to
    be in the exec namespace either -- so exec'ing just its source plus its
    regex constant avoids the whole chat.py import chain and is immune to
    import order.
    """
    import ast
    import re as re_module

    from news_backend.schemas.chat import CitationOut

    chat_py = os.path.join(_backend_dir, "news_backend", "routers", "chat.py")
    with open(chat_py) as fh:
        source = fh.read()
    tree = ast.parse(source, filename=chat_py)
    wanted_names = {"_INLINE_MARKER_RE"}
    nodes = [
        node for node in tree.body
        if (isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id in wanted_names for t in node.targets
            ))
        or (isinstance(node, ast.FunctionDef) and node.name == "_linkify_citations")
    ]
    module = ast.Module(body=nodes, type_ignores=[])
    ast.fix_missing_locations(module)
    namespace: dict = {"re": re_module, "CitationOut": CitationOut}
    exec(compile(module, chat_py, "exec"), namespace)
    return namespace["_linkify_citations"]


# ===================================================================== #
# Shared fixtures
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


def _make_plan(*subqueries: Subquery) -> QueryPlan:
    branch = AnalysisBranch(branch="test", importance="MEDIUM", subqueries=tuple(subqueries))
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
        lens_allocation=(
            type("L", (), {
                "lens": "India", "relevance_level": 3,
                "approximate_weight": "20-40%", "reason": "test",
            })(),
        ),
        india_relevance=type("IR", (), {
            "level": 3, "reason": "test", "treatment": "test",
        })(),
        central_scenario=type("CS", (), {
            "core_event_or_relationship": "test",
            "direct_effects": (), "reciprocal_effects": (),
            "key_mechanisms": (), "uncertainties": (),
        })(),
        analysis_branches=(branch,),
        scenario_matrix=(),
        critical_facts_to_establish=(),
        competing_interpretations_to_test=(),
        future_indicators=(),
        suggested_retrieval_order=tuple(sq.id for sq in subqueries),
    )


def _chunk_hit(article_id: int, chunk_number: int = 0, source_table: str = "scraped_articles") -> SearchHit:
    """Chunk-grain SearchHit -- doc_id == chunk_id (T32/T33 invariant)."""
    chunk_id = f"{source_table}-{article_id}-{chunk_number:04d}"
    return SearchHit(
        doc_id=chunk_id,
        chunk_id=chunk_id,
        article_id=article_id,
        sourceurl=f"http://example.com/{article_id}",
        content_hash=f"hash-{article_id}-{chunk_number}",
        source_domain="example.com",
        chunk_number=chunk_number,
        chunk_count=chunk_number + 1,
        heading=f"Article {article_id}",
        chunk_text=f"Content for article {article_id} chunk {chunk_number}",
        score=1.0,
        source={"scraped_at": "2026-01-01T00:00:00Z"},
        source_table=source_table,
    )


def _article_hit(article_id: int, source_table: str = "scraped_articles") -> SearchHit:
    """Article-grain SearchHit -- doc_id has no chunk suffix (T32's design;
    chunk_id/chunk_number/chunk_count are None, per requirements.md)."""
    doc_id = f"{source_table}-{article_id}"
    return SearchHit(
        doc_id=doc_id,
        chunk_id=None,
        article_id=article_id,
        sourceurl=f"http://example.com/article/{article_id}",
        content_hash=f"hash-{article_id}",
        source_domain="example.com",
        chunk_number=None,
        chunk_count=None,
        heading=f"Article {article_id}",
        chunk_text=f"Full article body for {article_id}",
        score=1.0,
        source={"scraped_at": "2026-01-01T00:00:00Z"},
        source_table=source_table,
    )


def _evidence_chunk(hit: SearchHit, *, subquery_ids=("sq1",), seed_rank: int = 1) -> EvidenceChunk:
    return EvidenceChunk(
        hit=hit,
        context_role="primary",
        seed_chunk_ids=(hit.chunk_id,) if hit.chunk_id else (),
        subquery_ids=subquery_ids,
        seed_rank=seed_rank,
    )


def _pack(plan: QueryPlan, chunks: tuple[EvidenceChunk, ...], *, degradations=()) -> EvidencePack:
    return EvidencePack(
        query_plan=plan,
        subquery_results=(),
        seeds=(),
        chunks=chunks,
        degradations=degradations,
    )


# ===================================================================== #
# 1. Chunk-grain round-trip baseline (T33 "unchanged in behaviour" clause)
# ===================================================================== #

class TestChunkGrainCitationRoundTripUnchanged:
    """Establishes, for the first time, a pinned baseline of reasoning.py's
    citation behaviour at chunk grain -- and proves it still holds after the
    chunk_id -> doc_id rename, since doc_id == chunk_id at chunk grain."""

    def _pack(self):
        sq = _make_subquery("sq1")
        plan = _make_plan(sq)
        hit1 = _chunk_hit(186, 1)
        hit2 = _chunk_hit(186, 2)
        return _pack(plan, (_evidence_chunk(hit1), _evidence_chunk(hit2))), hit1, hit2

    def test_parse_and_render_exact_ids(self):
        pack, hit1, hit2 = self._pack()
        raw = (
            '{"answer_markdown":"Claim one [C1]. Claim two [C2].",'
            f'"citations":[{{"marker":"C1","doc_ids":["{hit1.doc_id}"]}},'
            f'{{"marker":"C2","doc_ids":["{hit2.doc_id}"]}}],'
            '"limitations":[],"covered_subqueries":["sq1"],"unsupported_subqueries":[]}'
        )
        draft = parse_answer_draft(raw, pack)
        assert draft.citations == (
            Citation(marker="C1", doc_ids=(hit1.doc_id,)),
            Citation(marker="C2", doc_ids=(hit2.doc_id,)),
        )
        text = render_cited_answer(draft, pack)
        assert "Claim one [C1]. Claim two [C2]." in text
        assert "Sources" in text
        assert f"— chunks {hit1.doc_id}" in text
        assert f"— chunks {hit2.doc_id}" in text
        assert "scraped_articles-186-0001" in text
        assert "scraped_articles-186-0002" in text

    def test_normalize_repairs_missing_prefix(self):
        """The ':37' regex's original job: repair a doc_id emitted without its
        source-table prefix, using the numeric core alone -- chunk-shaped
        core is (article_id, chunk_number)."""
        pack, hit1, _ = self._pack()
        raw = (
            '{"answer_markdown":"Claim [C1].",'
            '"citations":[{"marker":"C1","doc_ids":["186-0001"]}],'
            '"limitations":[],"covered_subqueries":["sq1"],"unsupported_subqueries":[]}'
        )
        normalized = normalize_citations(raw, pack)
        draft = parse_answer_draft(normalized, pack)
        assert draft.citations == (Citation(marker="C1", doc_ids=(hit1.doc_id,)),)

    def test_normalize_rejects_ambiguous_or_unknown_prefix(self):
        pack, _, _ = self._pack()
        raw = (
            '{"answer_markdown":"Claim [C1].",'
            '"citations":[{"marker":"C1","doc_ids":["unknown_table-186-0001"]}],'
            '"limitations":[],"covered_subqueries":["sq1"],"unsupported_subqueries":[]}'
        )
        with pytest.raises(ReasoningValidationError, match="unknown source-table prefix"):
            normalize_citations(raw, pack)

    def test_normalize_rejects_malformed_core(self):
        pack, _, _ = self._pack()
        raw = (
            '{"answer_markdown":"Claim [C1].",'
            '"citations":[{"marker":"C1","doc_ids":["not-a-valid-id"]}],'
            '"limitations":[],"covered_subqueries":["sq1"],"unsupported_subqueries":[]}'
        )
        with pytest.raises(ReasoningValidationError, match="malformed numeric core"):
            normalize_citations(raw, pack)

    def test_render_evidence_payload_uses_doc_id_key(self):
        pack, hit1, hit2 = self._pack()
        rendered = render_evidence_payload(pack)
        assert rendered.included_doc_ids == (hit1.doc_id, hit2.doc_id)
        import json
        payload = json.loads(rendered.payload)
        ids_in_payload = {item["doc_id"] for item in payload["evidence_chunks"]}
        assert ids_in_payload == {hit1.doc_id, hit2.doc_id}
        assert all("chunk_id" not in item for item in payload["evidence_chunks"])

    def test_chat_linkify_citations(self):
        _linkify_citations = _load_linkify_citations()

        pack, hit1, _ = self._pack()
        draft = AnswerDraft(
            answer_markdown="Some claim.[C1]",
            citations=(Citation(marker="C1", doc_ids=(hit1.doc_id,)),),
            limitations=(), covered_subqueries=("sq1",), unsupported_subqueries=(),
        )

        text, citations = _linkify_citations(draft, pack)
        assert text == f"Some claim.[C1]({hit1.sourceurl})"
        assert len(citations) == 1
        assert citations[0].id == "C1"
        assert citations[0].url == hit1.sourceurl


# ===================================================================== #
# 1.6 Live path (_best_effort_synthesis_draft): raw doc_id in brackets
# ===================================================================== #

class TestBestEffortSynthesisRawDocIdFallback:
    """The live model sometimes bypasses the [Cn] marker contract entirely
    and writes the raw doc_id straight into the answer text, e.g.
    "[scraped_articles-186-0001]". Before this fix these were never
    linkified and never counted as citations at all. Now a valid one is
    recovered as its own new citation; an unrecoverable one is removed
    entirely rather than left as broken, untraceable text."""

    def _pack(self):
        sq = _make_subquery("sq1")
        plan = _make_plan(sq)
        hit1 = _chunk_hit(186, 1)
        hit2 = _chunk_hit(186, 2)
        return _pack(plan, (_evidence_chunk(hit1), _evidence_chunk(hit2))), hit1, hit2

    def test_single_raw_doc_id_recovered_as_new_citation(self):
        pack, hit1, _ = self._pack()
        raw = (
            f'{{"answer_markdown":"Claim one [{hit1.doc_id}].",'
            '"citations":[],'
            '"limitations":[],"covered_subqueries":["sq1"],"unsupported_subqueries":[]}'
        )
        draft = _best_effort_synthesis_draft(raw, pack, allowed_doc_ids=(hit1.doc_id,))
        assert draft.answer_markdown == "Claim one [C1]."
        assert draft.citations == (Citation(marker="C1", doc_ids=(hit1.doc_id,)),)

    def test_unavailable_raw_doc_id_removed_entirely(self):
        pack, hit1, _ = self._pack()
        raw = (
            '{"answer_markdown":"Claim one [scraped_articles-999999].",'
            '"citations":[],'
            '"limitations":[],"covered_subqueries":["sq1"],"unsupported_subqueries":[]}'
        )
        draft = _best_effort_synthesis_draft(raw, pack, allowed_doc_ids=(hit1.doc_id,))
        assert draft.answer_markdown == "Claim one ."
        assert draft.citations == ()

    def test_grouped_raw_doc_ids_partial_validity(self):
        pack, hit1, hit2 = self._pack()
        raw = (
            f'{{"answer_markdown":"Claim [{hit1.doc_id}, scraped_articles-999999, {hit2.doc_id}].",'
            '"citations":[],'
            '"limitations":[],"covered_subqueries":["sq1"],"unsupported_subqueries":[]}'
        )
        draft = _best_effort_synthesis_draft(raw, pack, allowed_doc_ids=(hit1.doc_id, hit2.doc_id))
        assert draft.answer_markdown == "Claim [C1][C2]."
        assert draft.citations == (
            Citation(marker="C1", doc_ids=(hit1.doc_id,)),
            Citation(marker="C2", doc_ids=(hit2.doc_id,)),
        )

    def test_all_invalid_in_group_removes_bracket_entirely(self):
        pack, hit1, _ = self._pack()
        raw = (
            '{"answer_markdown":"Claim [scraped_articles-999999, scraped_articles-888888].",'
            '"citations":[],'
            '"limitations":[],"covered_subqueries":["sq1"],"unsupported_subqueries":[]}'
        )
        draft = _best_effort_synthesis_draft(raw, pack, allowed_doc_ids=(hit1.doc_id,))
        assert draft.answer_markdown == "Claim ."
        assert draft.citations == ()

    def test_raw_doc_id_marker_numbering_continues_after_declared_citations(self):
        pack, hit1, hit2 = self._pack()
        raw = (
            f'{{"answer_markdown":"Declared [C1]. Raw [{hit2.doc_id}].",'
            f'"citations":[{{"marker":"C1","doc_ids":["{hit1.doc_id}"]}}],'
            '"limitations":[],"covered_subqueries":["sq1"],"unsupported_subqueries":[]}'
        )
        draft = _best_effort_synthesis_draft(raw, pack, allowed_doc_ids=(hit1.doc_id, hit2.doc_id))
        assert draft.answer_markdown == "Declared [C1]. Raw [C2]."
        assert draft.citations == (
            Citation(marker="C1", doc_ids=(hit1.doc_id,)),
            Citation(marker="C2", doc_ids=(hit2.doc_id,)),
        )

    def test_marker_form_unaffected_by_raw_doc_id_pass(self):
        """A plain [Cn] marker (no hyphen) must never be mistaken for a raw
        doc_id token -- the raw-doc-id regex requires a hyphenated shape."""
        pack, hit1, _ = self._pack()
        raw = (
            '{"answer_markdown":"Claim [C1].",'
            f'"citations":[{{"marker":"C1","doc_ids":["{hit1.doc_id}"]}}],'
            '"limitations":[],"covered_subqueries":["sq1"],"unsupported_subqueries":[]}'
        )
        draft = _best_effort_synthesis_draft(raw, pack, allowed_doc_ids=(hit1.doc_id,))
        assert draft.answer_markdown == "Claim [C1]."
        assert draft.citations == (Citation(marker="C1", doc_ids=(hit1.doc_id,)),)


# ===================================================================== #
# 1.5 Live path (_best_effort_synthesis_draft): grouped inline markers
# ===================================================================== #

class TestBestEffortSynthesisGroupedMarkers:
    """The live model sometimes writes several markers in one bracket, e.g.
    "[C1, C2]", instead of the prompted one-marker-per-bracket form. Before
    this fix, every citation whose only inline appearance was inside such a
    group was silently dropped (the exact-substring check "[C1]" in answer
    never matched "[C1, C2]"), so it never reached draft.citations, never
    appeared in the rendered Sources list, and was never linkified."""

    def _pack(self):
        sq = _make_subquery("sq1")
        plan = _make_plan(sq)
        hit1 = _chunk_hit(186, 1)
        hit2 = _chunk_hit(186, 2)
        return _pack(plan, (_evidence_chunk(hit1), _evidence_chunk(hit2))), hit1, hit2

    def test_grouped_marker_expanded_and_both_citations_recovered(self):
        pack, hit1, hit2 = self._pack()
        raw = (
            '{"answer_markdown":"Claim one and two [C1, C2].",'
            f'"citations":[{{"marker":"C1","doc_ids":["{hit1.doc_id}"]}},'
            f'{{"marker":"C2","doc_ids":["{hit2.doc_id}"]}}],'
            '"limitations":[],"covered_subqueries":["sq1"],"unsupported_subqueries":[]}'
        )
        draft = _best_effort_synthesis_draft(raw, pack, allowed_doc_ids=(hit1.doc_id, hit2.doc_id))
        assert draft.citations == (
            Citation(marker="C1", doc_ids=(hit1.doc_id,)),
            Citation(marker="C2", doc_ids=(hit2.doc_id,)),
        )
        assert draft.answer_markdown == "Claim one and two [C1][C2]."

    def test_three_way_grouped_marker(self):
        sq = _make_subquery("sq1")
        plan = _make_plan(sq)
        hit1, hit2, hit3 = _chunk_hit(186, 1), _chunk_hit(186, 2), _chunk_hit(186, 3)
        pack = _pack(plan, (_evidence_chunk(hit1), _evidence_chunk(hit2), _evidence_chunk(hit3)))
        raw = (
            '{"answer_markdown":"Claim [C1, C2, C3].",'
            f'"citations":[{{"marker":"C1","doc_ids":["{hit1.doc_id}"]}},'
            f'{{"marker":"C2","doc_ids":["{hit2.doc_id}"]}},'
            f'{{"marker":"C3","doc_ids":["{hit3.doc_id}"]}}],'
            '"limitations":[],"covered_subqueries":["sq1"],"unsupported_subqueries":[]}'
        )
        draft = _best_effort_synthesis_draft(
            raw, pack, allowed_doc_ids=(hit1.doc_id, hit2.doc_id, hit3.doc_id)
        )
        assert len(draft.citations) == 3
        assert draft.answer_markdown == "Claim [C1][C2][C3]."

    def test_duplicate_marker_within_group_left_as_authored(self):
        """A group refuses to expand (duplicate marker); best-effort must not
        throw, so the text is left exactly as the model wrote it -- meaning
        the (arguably malformed) citation is dropped, same as pre-fix
        behaviour, rather than raising."""
        pack, hit1, _ = self._pack()
        raw = (
            '{"answer_markdown":"Claim [C1, C1].",'
            f'"citations":[{{"marker":"C1","doc_ids":["{hit1.doc_id}"]}}],'
            '"limitations":[],"covered_subqueries":["sq1"],"unsupported_subqueries":[]}'
        )
        draft = _best_effort_synthesis_draft(raw, pack, allowed_doc_ids=(hit1.doc_id,))
        assert draft.answer_markdown == "Claim [C1, C1]."
        assert draft.citations == ()

    def test_single_marker_unaffected(self):
        pack, hit1, hit2 = self._pack()
        raw = (
            '{"answer_markdown":"Claim one [C1]. Claim two [C2].",'
            f'"citations":[{{"marker":"C1","doc_ids":["{hit1.doc_id}"]}},'
            f'{{"marker":"C2","doc_ids":["{hit2.doc_id}"]}}],'
            '"limitations":[],"covered_subqueries":["sq1"],"unsupported_subqueries":[]}'
        )
        draft = _best_effort_synthesis_draft(raw, pack, allowed_doc_ids=(hit1.doc_id, hit2.doc_id))
        assert draft.answer_markdown == "Claim one [C1]. Claim two [C2]."
        assert len(draft.citations) == 2


# ===================================================================== #
# 2. Article-grain citation flow (first coverage of this path at this grain)
# ===================================================================== #

class TestArticleGrainCitationFlow:
    def _pack(self):
        sq = _make_subquery("sq1")
        plan = _make_plan(sq)
        hit1 = _article_hit(42, "scraped_articles")
        hit2 = _article_hit(7, "scraped_articles_trusted")
        return _pack(plan, (_evidence_chunk(hit1), _evidence_chunk(hit2))), hit1, hit2

    def test_doc_id_has_no_chunk_suffix(self):
        _, hit1, hit2 = self._pack()
        assert hit1.doc_id == "scraped_articles-42"
        assert hit2.doc_id == "scraped_articles_trusted-7"
        assert hit1.chunk_id is None
        assert hit1.chunk_number is None
        assert hit1.chunk_count is None

    def test_parse_and_render_exact_ids(self):
        pack, hit1, hit2 = self._pack()
        raw = (
            '{"answer_markdown":"Claim one [C1]. Claim two [C2].",'
            f'"citations":[{{"marker":"C1","doc_ids":["{hit1.doc_id}"]}},'
            f'{{"marker":"C2","doc_ids":["{hit2.doc_id}"]}}],'
            '"limitations":[],"covered_subqueries":["sq1"],"unsupported_subqueries":[]}'
        )
        draft = parse_answer_draft(raw, pack)
        assert draft.citations == (
            Citation(marker="C1", doc_ids=(hit1.doc_id,)),
            Citation(marker="C2", doc_ids=(hit2.doc_id,)),
        )
        text = render_cited_answer(draft, pack)
        assert "scraped_articles-42" in text
        assert "scraped_articles_trusted-7" in text

    def test_normalize_repairs_missing_prefix_doc_shaped(self):
        """The shape-driven repair's new job (T33): a doc-shaped id (no chunk
        suffix) emitted without its source-table prefix is still repairable,
        via the doc-shaped core (article_id,) -- the exact scenario the old
        chunk-only regex could never match (it required a -NNNN suffix)."""
        pack, hit1, _ = self._pack()
        raw = (
            '{"answer_markdown":"Claim [C1].",'
            '"citations":[{"marker":"C1","doc_ids":["42"]}],'
            '"limitations":[],"covered_subqueries":["sq1"],"unsupported_subqueries":[]}'
        )
        normalized = normalize_citations(raw, pack)
        draft = parse_answer_draft(normalized, pack)
        assert draft.citations == (Citation(marker="C1", doc_ids=(hit1.doc_id,)),)

    def test_normalize_rejects_unknown_prefix_doc_shaped(self):
        pack, _, _ = self._pack()
        raw = (
            '{"answer_markdown":"Claim [C1].",'
            '"citations":[{"marker":"C1","doc_ids":["unknown_table-42"]}],'
            '"limitations":[],"covered_subqueries":["sq1"],"unsupported_subqueries":[]}'
        )
        with pytest.raises(ReasoningValidationError, match="unknown source-table prefix"):
            normalize_citations(raw, pack)

    def test_normalize_rejects_malformed_core_doc_shaped(self):
        pack, _, _ = self._pack()
        raw = (
            '{"answer_markdown":"Claim [C1].",'
            '"citations":[{"marker":"C1","doc_ids":["not-numeric-at-all-x"]}],'
            '"limitations":[],"covered_subqueries":["sq1"],"unsupported_subqueries":[]}'
        )
        with pytest.raises(ReasoningValidationError, match="malformed numeric core"):
            normalize_citations(raw, pack)

    def test_render_evidence_payload_uses_doc_id_key(self):
        pack, hit1, hit2 = self._pack()
        rendered = render_evidence_payload(pack)
        assert rendered.included_doc_ids == (hit1.doc_id, hit2.doc_id)

    def test_chat_linkify_citations(self):
        _linkify_citations = _load_linkify_citations()

        pack, hit1, _ = self._pack()
        draft = AnswerDraft(
            answer_markdown="Some claim.[C1]",
            citations=(Citation(marker="C1", doc_ids=(hit1.doc_id,)),),
            limitations=(), covered_subqueries=("sq1",), unsupported_subqueries=(),
        )

        text, citations = _linkify_citations(draft, pack)
        assert text == f"Some claim.[C1]({hit1.sourceurl})"
        assert len(citations) == 1
        assert citations[0].id == "C1"
        assert citations[0].url == hit1.sourceurl

    def test_memory_capsule_derive_citation_anchor(self):
        """derive_capsule (memory_capsule.py) also keys off doc_id now --
        confirm it resolves an article-grain citation to a real anchor."""
        from rag_pipeline_updated.memory_capsule import derive_capsule
        from rag_pipeline_updated.reasoning import AnswerDraft, Citation, CitedAnswer

        pack, hit1, _ = self._pack()
        draft = AnswerDraft(
            answer_markdown=f"Claim [C1].",
            citations=(Citation(marker="C1", doc_ids=(hit1.doc_id,)),),
            limitations=(),
            covered_subqueries=("sq1",),
            unsupported_subqueries=(),
        )
        answer = CitedAnswer(text="Claim [C1].", draft=draft, evidence_doc_ids=(hit1.doc_id,))
        capsule = derive_capsule(
            turn_id="T1",
            submitted_query="q",
            resolved_query="q",
            plan=pack.query_plan,
            evidence=pack,
            answer=answer,
        )
        assert len(capsule.citation_anchors) == 1
        assert capsule.citation_anchors[0].doc_id == hit1.doc_id
        assert capsule.citation_anchors[0].sourceurl == hit1.sourceurl


# ===================================================================== #
# 2.5 chat.py's _linkify_citations: inline [C1](url) markdown links built
# from reasoning.py's already-validated draft.citations (replaces the old,
# broken _extract_and_strip_citations mechanism, which re-scanned raw
# [doc_id] brackets that the live synthesis prompt never actually emits --
# it writes [C1]/[C2] markers instead, per synthesis_v1.md).
# ===================================================================== #

class TestLinkifyCitations:
    def test_single_marker_becomes_inline_link(self):
        _linkify_citations = _load_linkify_citations()
        pack, hit1, _ = TestChunkGrainCitationRoundTripUnchanged()._pack()
        draft = AnswerDraft(
            answer_markdown="Claim one [C1].",
            citations=(Citation(marker="C1", doc_ids=(hit1.doc_id,)),),
            limitations=(), covered_subqueries=("sq1",), unsupported_subqueries=(),
        )
        text, citations = _linkify_citations(draft, pack)
        assert text == f"Claim one [C1]({hit1.sourceurl})."
        assert len(citations) == 1

    def test_multiple_markers_each_get_own_url(self):
        _linkify_citations = _load_linkify_citations()
        pack, hit1, hit2 = TestChunkGrainCitationRoundTripUnchanged()._pack()
        draft = AnswerDraft(
            answer_markdown="Claim one [C1]. Claim two [C2].",
            citations=(
                Citation(marker="C1", doc_ids=(hit1.doc_id,)),
                Citation(marker="C2", doc_ids=(hit2.doc_id,)),
            ),
            limitations=(), covered_subqueries=("sq1",), unsupported_subqueries=(),
        )
        text, citations = _linkify_citations(draft, pack)
        assert text == (
            f"Claim one [C1]({hit1.sourceurl}). "
            f"Claim two [C2]({hit2.sourceurl})."
        )
        assert [c.id for c in citations] == ["C1", "C2"]
        assert [c.url for c in citations] == [hit1.sourceurl, hit2.sourceurl]

    def test_marker_without_validated_citation_left_plain(self):
        """[C7] was written by the model but never validated into
        draft.citations (e.g. failed reasoning.py's checks, or was never
        declared) -- it must be left as plain, unlinked text, not stripped
        and not errored on."""
        _linkify_citations = _load_linkify_citations()
        pack, hit1, _ = TestChunkGrainCitationRoundTripUnchanged()._pack()
        draft = AnswerDraft(
            answer_markdown="Claim one [C1]. Unsupported claim [C7].",
            citations=(Citation(marker="C1", doc_ids=(hit1.doc_id,)),),
            limitations=(), covered_subqueries=("sq1",), unsupported_subqueries=(),
        )
        text, citations = _linkify_citations(draft, pack)
        assert text == f"Claim one [C1]({hit1.sourceurl}). Unsupported claim [C7]."
        assert len(citations) == 1

    def test_no_citations_leaves_markers_untouched(self):
        _linkify_citations = _load_linkify_citations()
        pack, _, _ = TestChunkGrainCitationRoundTripUnchanged()._pack()
        draft = AnswerDraft(
            answer_markdown="Claim with no valid citation [C1].",
            citations=(), limitations=(), covered_subqueries=("sq1",),
            unsupported_subqueries=(),
        )
        text, citations = _linkify_citations(draft, pack)
        assert text == "Claim with no valid citation [C1]."
        assert citations == []

    def test_returned_citations_have_correct_fields(self):
        _linkify_citations = _load_linkify_citations()
        pack, hit1, _ = TestChunkGrainCitationRoundTripUnchanged()._pack()
        draft = AnswerDraft(
            answer_markdown="Claim [C1].",
            citations=(Citation(marker="C1", doc_ids=(hit1.doc_id,)),),
            limitations=(), covered_subqueries=("sq1",), unsupported_subqueries=(),
        )
        _, citations = _linkify_citations(draft, pack)
        assert len(citations) == 1
        out = citations[0]
        assert out.id == "C1"
        assert out.url == hit1.sourceurl
        assert out.title == hit1.heading.strip()
        assert out.snippet == hit1.chunk_text.strip()

    def test_snippet_truncated_at_240_chars(self):
        _linkify_citations = _load_linkify_citations()
        sq = _make_subquery("sq1")
        plan = _make_plan(sq)
        hit = _chunk_hit(186, 1)
        long_text = "x" * 300
        long_hit = SearchHit(
            doc_id=hit.doc_id, chunk_id=hit.chunk_id, article_id=hit.article_id,
            sourceurl=hit.sourceurl, content_hash=hit.content_hash,
            source_domain=hit.source_domain, chunk_number=hit.chunk_number,
            chunk_count=hit.chunk_count, heading=hit.heading,
            chunk_text=long_text, score=hit.score, source=hit.source,
            source_table=hit.source_table,
        )
        pack = _pack(plan, (_evidence_chunk(long_hit),))
        draft = AnswerDraft(
            answer_markdown="Claim [C1].",
            citations=(Citation(marker="C1", doc_ids=(long_hit.doc_id,)),),
            limitations=(), covered_subqueries=("sq1",), unsupported_subqueries=(),
        )
        _, citations = _linkify_citations(draft, pack)
        assert len(citations[0].snippet) == 243  # 240 chars + "..."
        assert citations[0].snippet.endswith("...")
        assert citations[0].snippet.startswith("x" * 240)

    def test_works_at_article_grain(self):
        _linkify_citations = _load_linkify_citations()
        pack, hit1, hit2 = TestArticleGrainCitationFlow()._pack()
        draft = AnswerDraft(
            answer_markdown="Claim one [C1]. Claim two [C2].",
            citations=(
                Citation(marker="C1", doc_ids=(hit1.doc_id,)),
                Citation(marker="C2", doc_ids=(hit2.doc_id,)),
            ),
            limitations=(), covered_subqueries=("sq1",), unsupported_subqueries=(),
        )
        text, citations = _linkify_citations(draft, pack)
        assert text == (
            f"Claim one [C1]({hit1.sourceurl}). "
            f"Claim two [C2]({hit2.sourceurl})."
        )
        assert [c.url for c in citations] == [hit1.sourceurl, hit2.sourceurl]

    def test_sanitize_answer_preserves_inline_markdown_links(self):
        """The output sanitizer (guardrails.sanitize_answer, called right
        after _linkify_citations in chat.py's /api/chat handler) must not
        mangle embedded [C1](url) markdown link syntax for a normal, safe
        answer -- it's all-or-nothing (unchanged, or replaced wholesale with
        a safe refusal), never a partial rewrite."""
        from rag_pipeline_updated.guardrails import sanitize_answer

        _linkify_citations = _load_linkify_citations()
        pack, hit1, _ = TestChunkGrainCitationRoundTripUnchanged()._pack()
        draft = AnswerDraft(
            answer_markdown="Claim one [C1].",
            citations=(Citation(marker="C1", doc_ids=(hit1.doc_id,)),),
            limitations=(), covered_subqueries=("sq1",), unsupported_subqueries=(),
        )
        text, _ = _linkify_citations(draft, pack)
        assert f"[C1]({hit1.sourceurl})" in text
        sanitised = sanitize_answer(text)
        assert sanitised == text


# ===================================================================== #
# 3. retrieval.py identity keying at article grain (all chunk_id None)
# ===================================================================== #

class TestRetrievalDocIdKeyingAtArticleGrain:
    """At article grain every hit's chunk_id is None (T32). If fusion/dedupe
    were still chunk_id-keyed, every article-grain hit would collide on the
    same None key and be silently collapsed to one. doc_id-keying (T33) must
    not do that."""

    def test_fuse_rankings_keeps_distinct_article_grain_hits(self):
        hit1 = _article_hit(1)
        hit2 = _article_hit(2)
        hit3 = _article_hit(3)
        assert hit1.chunk_id is None and hit2.chunk_id is None and hit3.chunk_id is None
        candidates = fuse_rankings([hit1, hit2], [hit2, hit3])
        doc_ids = {c.hit.doc_id for c in candidates}
        assert doc_ids == {hit1.doc_id, hit2.doc_id, hit3.doc_id}
        assert len(candidates) == 3

    def test_dedupe_by_doc_id_keeps_distinct_article_grain_hits(self):
        hit1 = _article_hit(1)
        hit2 = _article_hit(2)
        candidates = [
            RetrievalCandidate(hit=hit1, bm25_rank=1, vector_rank=None, rrf_score=0.1),
            RetrievalCandidate(hit=hit2, bm25_rank=2, vector_rank=None, rrf_score=0.05),
        ]
        unique = _dedupe_by_doc_id(candidates)
        assert len(unique) == 2
        assert {c.hit.doc_id for c in unique} == {hit1.doc_id, hit2.doc_id}
