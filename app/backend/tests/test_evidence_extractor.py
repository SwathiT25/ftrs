"""Offline tests for T51's deterministic evidence passage extraction.

Covers: paragraph/sentence splitting with exact offset round-trips, scoring
by query-term overlap, per-subquery reservation (review #052 finding 3),
sentence-boundary-safe truncation with no mid-sentence fragments (finding 2),
the lead-passage/low-confidence fallback (finding 4), the
``extraction_enabled`` feature flag (finding 1), profile-resolved field
identity (never raw ``_source`` keys), doc_id/citation preservation, and
budget enforcement (``max_chars_per_chunk``/``max_total_chars`` reused, not
reimplemented).

No live services; offline only.
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest

from rag_pipeline_updated.contracts import AnalysisBranch, QueryPlan, Subquery
from rag_pipeline_updated.evidence_extractor import (
    EvidenceCard,
    EvidencePassage,
    build_evidence_card,
    extract_query_terms,
    query_terms_for_subqueries,
    split_into_passages,
    truncate_without_fragment,
)
from rag_pipeline_updated.reasoning import EvidenceRenderConfig, render_evidence_payload
from rag_pipeline_updated.retrieval import EvidenceChunk, EvidencePack, SearchHit


# ===================================================================== #
# Shared fixtures
# ===================================================================== #

def _sq(
    subquery_id: str,
    question: str,
    keyword_query: str = "",
    expected_evidence: tuple[str, ...] = (),
) -> Subquery:
    return Subquery(
        id=subquery_id,
        question=question,
        semantic_query=question,
        keyword_query=keyword_query or question,
        entities_and_aliases=(),
        date_range="2024-01-01",
        metadata_filters={},
        priority="MEDIUM",
        dependencies=(),
        purpose="test",
        expected_evidence=expected_evidence,
        relevance_to_original_query="relevant",
    )


def _plan(*subqueries: Subquery, original_query: str = "Test query") -> QueryPlan:
    branch = AnalysisBranch(branch="test", importance="MEDIUM", subqueries=tuple(subqueries))
    return QueryPlan(
        original_query=original_query,
        normalized_query=original_query.lower(),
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


def _hit(
    doc_id: str,
    chunk_text: str,
    *,
    article_id: int | str = 1,
    source_table: str = "scraped_articles",
    source_domain: str | None = "example.com",
    heading: str = "Some heading",
    sourceurl: str = "http://example.com/1",
) -> SearchHit:
    return SearchHit(
        doc_id=doc_id,
        chunk_id=None,
        article_id=article_id,
        sourceurl=sourceurl,
        content_hash=f"hash-{doc_id}",
        source_domain=source_domain,
        chunk_number=None,
        chunk_count=None,
        heading=heading,
        chunk_text=chunk_text,
        score=1.0,
        # Deliberately includes raw title/url-shaped keys under DIFFERENT
        # values than the canonical fields above, so a test can prove the
        # extractor never reaches past the already-resolved SearchHit
        # attributes into `.source` for identity/display fields.
        source={"title": "WRONG-should-never-be-read", "url": "http://wrong.example/should-not-be-read"},
        source_table=source_table,
    )


def _chunk(hit: SearchHit, *, subquery_ids=("sq1",), context_role="primary") -> EvidenceChunk:
    return EvidenceChunk(
        hit=hit,
        context_role=context_role,
        seed_chunk_ids=(),
        subquery_ids=subquery_ids,
        seed_rank=1,
    )


# ===================================================================== #
# 1. Deterministic sentence/paragraph splitting + offset round-trip
# ===================================================================== #

class TestSplitIntoPassages:
    def test_empty_text_yields_no_passages(self):
        assert split_into_passages("") == []

    def test_multi_paragraph_text_splits_on_blank_lines(self):
        text = "First paragraph here.\n\nSecond paragraph here.\n\nThird one."
        spans = split_into_passages(text)
        assert [s[0] for s in spans] == [
            "First paragraph here.",
            "Second paragraph here.",
            "Third one.",
        ]

    def test_offsets_map_back_exactly_into_source_text(self):
        text = "First paragraph here.\n\nSecond paragraph here.\n\nThird one."
        for passage_text, start, end in split_into_passages(text):
            assert text[start:end] == passage_text

    def test_single_paragraph_falls_back_to_sentence_split(self):
        text = "Sentence one is here. Sentence two follows. Sentence three ends it."
        spans = split_into_passages(text)
        assert [s[0] for s in spans] == [
            "Sentence one is here.",
            "Sentence two follows.",
            "Sentence three ends it.",
        ]
        for passage_text, start, end in spans:
            assert text[start:end] == passage_text

    def test_no_sentence_boundary_yields_single_whole_span(self):
        text = "no punctuation at all just words"
        spans = split_into_passages(text)
        assert len(spans) == 1
        passage_text, start, end = spans[0]
        assert passage_text == text
        assert (start, end) == (0, len(text))


# ===================================================================== #
# 2. Sentence-boundary-safe truncation (review #052 finding 2)
# ===================================================================== #

class TestTruncateWithoutFragment:
    def test_text_within_budget_is_unchanged(self):
        assert truncate_without_fragment("Short.", 100) == "Short."

    def test_keeps_only_complete_sentences_within_budget(self):
        text = "One sentence here. Two sentence here. Three sentence here."
        # Budget covers exactly the first sentence plus a bit, not the second.
        fitted = truncate_without_fragment(text, 25)
        assert fitted == "One sentence here."
        assert text[: len(fitted)] == fitted
        assert not fitted.rstrip().endswith(("here", "sent"))  # no fragment

    def test_oversized_atomic_sentence_is_skipped_not_returned_whole(self):
        text = "This single sentence is much longer than the tiny character budget given."
        fitted = truncate_without_fragment(text, 10)
        # No complete sentence fits in 10 chars -- review #053 finding 1:
        # the oversized sentence must be skipped (empty), never returned
        # whole, or the hard character budget stops being hard.
        assert fitted == ""
        assert text[: len(fitted)] == fitted

    def test_multiple_sentences_first_exceeds_budget_alone_is_skipped(self):
        text = "This first sentence alone is already longer than the budget. Short one."
        fitted = truncate_without_fragment(text, 20)
        assert fitted == ""
        assert text[: len(fitted)] == fitted

    def test_result_is_always_exact_prefix_of_source(self):
        text = "Alpha sentence one. Beta sentence two. Gamma sentence three. Delta four."
        for budget in (5, 15, 25, 40, 100):
            fitted = truncate_without_fragment(text, budget)
            assert text[: len(fitted)] == fitted


# ===================================================================== #
# 3. Query-term extraction
# ===================================================================== #

class TestQueryTerms:
    def test_stopwords_and_short_words_dropped(self):
        terms = extract_query_terms("What is the impact of the new policy on trade?")
        assert "the" not in terms
        assert "is" not in terms
        assert "of" not in terms
        assert "on" not in terms
        assert "impact" in terms
        assert "policy" in terms
        assert "trade" in terms

    def test_query_terms_for_subqueries_matches_attributed_subquery(self):
        sq1 = _sq("sq1", "What is the tariff impact on semiconductors?")
        sq2 = _sq("sq2", "How did diplomacy affect shipping routes?")
        plan = _plan(sq1, sq2)
        terms = query_terms_for_subqueries(plan, ("sq2",))
        assert "shipping" in terms
        assert "tariff" not in terms

    def test_falls_back_to_all_subqueries_when_none_match(self):
        sq1 = _sq("sq1", "What is the tariff impact on semiconductors?")
        plan = _plan(sq1)
        terms = query_terms_for_subqueries(plan, ("does-not-exist",))
        assert "tariff" in terms

    def test_expected_evidence_terms_are_included(self):
        sq1 = _sq(
            "sq1", "What happened?", expected_evidence=("port congestion statistics",)
        )
        plan = _plan(sq1)
        terms = query_terms_for_subqueries(plan, ("sq1",))
        assert "congestion" in terms


# ===================================================================== #
# 4. Per-subquery reservation + deterministic global fill (finding 3)
# ===================================================================== #

class TestBuildEvidenceCardPerSubqueryReservation:
    def test_each_attributed_subquery_keeps_its_own_relevant_passage(self):
        text = (
            "Tariffs on semiconductors rose sharply this quarter.\n\n"
            "Diplomatic talks over shipping routes made progress.\n\n"
            "An unrelated paragraph about neither topic at all."
        )
        hit = _hit("scraped_articles-1", text)
        sq1 = _sq("sqA", "What is the tariff impact on semiconductors?")
        sq2 = _sq("sqB", "How did diplomacy affect shipping routes?")
        plan = _plan(sq1, sq2)
        chunk = _chunk(hit, subquery_ids=("sqA", "sqB"))
        card = build_evidence_card(chunk, plan, max_passages=2, max_chars_per_chunk=200)
        joined = card.text
        assert "Tariffs on semiconductors" in joined
        assert "Diplomatic talks" in joined
        assert not card.low_confidence

    def test_one_subquerys_only_relevant_passage_is_not_displaced(self):
        # sqB's only relevant passage is the 3rd paragraph; sqA's terms
        # otherwise dominate every other paragraph. With max_passages=2, a
        # pure global ranking over a merged term union could drop sqB's
        # passage entirely -- per-subquery reservation must not.
        text = (
            "Tariffs on semiconductors rose sharply this quarter, tariffs everywhere.\n\n"
            "Semiconductor tariffs discussed again in trade tariffs context.\n\n"
            "Diplomatic talks over shipping routes made progress."
        )
        hit = _hit("scraped_articles-1", text)
        sqA = _sq("sqA", "What is the tariff impact on semiconductors?")
        sqB = _sq("sqB", "How did diplomacy affect shipping routes?")
        plan = _plan(sqA, sqB)
        chunk = _chunk(hit, subquery_ids=("sqA", "sqB"))
        card = build_evidence_card(chunk, plan, max_passages=2, max_chars_per_chunk=200)
        assert "Diplomatic talks" in card.text

    def test_matched_subquery_ids_recorded_on_passages(self):
        text = "Tariffs on semiconductors rose sharply this quarter."
        hit = _hit("scraped_articles-1", text)
        sq1 = _sq("sq1", "What is the tariff impact on semiconductors?")
        plan = _plan(sq1)
        chunk = _chunk(hit, subquery_ids=("sq1",))
        card = build_evidence_card(chunk, plan, max_passages=1, max_chars_per_chunk=200)
        assert card.passages[0].matched_subquery_ids == ("sq1",)


# ===================================================================== #
# 5. Deterministic selection, ordering, and the empty-terms fallback
# ===================================================================== #

class TestBuildEvidenceCard:
    def test_selects_highest_scoring_passages_then_reorders_by_source_position(self):
        text = (
            "Irrelevant opening paragraph about the weather today.\n\n"
            "Tariffs on semiconductors rose sharply this quarter.\n\n"
            "Another irrelevant paragraph about sports scores.\n\n"
            "Semiconductor tariffs are expected to affect trade routes."
        )
        hit = _hit("scraped_articles-1", text)
        chunk = _chunk(hit)
        sq1 = _sq("sq1", "semiconductor tariffs trade")
        plan = _plan(sq1)
        card = build_evidence_card(chunk, plan, max_passages=2, max_chars_per_chunk=200)
        assert len(card.passages) == 2
        assert "Tariffs on semiconductors" in card.passages[0].text
        assert "Semiconductor tariffs are expected" in card.passages[1].text
        assert card.passages[0].start_offset < card.passages[1].start_offset

    def test_no_query_terms_falls_back_to_source_order_deterministically(self):
        text = "First sentence here. Second sentence here. Third sentence here."
        hit = _hit("scraped_articles-1", text)
        # A subquery whose text yields no extractable terms at all.
        sq1 = _sq("sq1", "?? ok to no", keyword_query="ok to no")
        plan = _plan(sq1, original_query="ok")
        chunk = _chunk(hit, subquery_ids=("sq1",))
        card = build_evidence_card(chunk, plan, max_passages=2, max_chars_per_chunk=200)
        assert len(card.passages) == 2
        assert card.passages[0].text == "First sentence here."
        assert card.passages[1].text == "Second sentence here."
        assert card.low_confidence

    def test_deterministic_repeat_runs_produce_identical_result(self):
        text = (
            "Alpha paragraph about trade policy.\n\n"
            "Beta paragraph about something else entirely.\n\n"
            "Gamma paragraph about trade policy again."
        )
        hit = _hit("scraped_articles-1", text)
        chunk = _chunk(hit)
        sq1 = _sq("sq1", "trade policy")
        plan = _plan(sq1)
        first = build_evidence_card(chunk, plan, max_passages=2, max_chars_per_chunk=100)
        second = build_evidence_card(chunk, plan, max_passages=2, max_chars_per_chunk=100)
        assert first == second

    def test_passage_text_and_offsets_map_back_to_source_chunk_text(self):
        text = "One paragraph.\n\nTwo paragraph mentions trade heavily.\n\nThree paragraph."
        hit = _hit("scraped_articles-1", text)
        chunk = _chunk(hit)
        sq1 = _sq("sq1", "trade")
        plan = _plan(sq1)
        card = build_evidence_card(chunk, plan, max_passages=3, max_chars_per_chunk=500)
        for passage in card.passages:
            assert text[passage.start_offset:passage.end_offset] == passage.text

    def test_rejects_non_positive_budgets(self):
        hit = _hit("scraped_articles-1", "Some text.")
        chunk = _chunk(hit)
        plan = _plan(_sq("sq1", "text"))
        with pytest.raises(ValueError):
            build_evidence_card(chunk, plan, max_passages=0, max_chars_per_chunk=100)
        with pytest.raises(ValueError):
            build_evidence_card(chunk, plan, max_passages=1, max_chars_per_chunk=0)


# ===================================================================== #
# 6. Lead-passage / low-confidence fallback (review #052 finding 4)
# ===================================================================== #

class TestLowConfidenceLeadFallback:
    def test_all_zero_scores_reserves_lead_passage_and_flags_low_confidence(self):
        text = (
            "Lead paragraph opens the article with context.\n\n"
            "Middle paragraph continues.\n\n"
            "Closing paragraph wraps up."
        )
        hit = _hit("scraped_articles-1", text)
        sq1 = _sq("sq1", "totally unrelated nonmatching query terms")
        plan = _plan(sq1)
        chunk = _chunk(hit, subquery_ids=("sq1",))
        card = build_evidence_card(chunk, plan, max_passages=1, max_chars_per_chunk=200)
        assert card.low_confidence is True
        assert card.passages[0].text.startswith("Lead paragraph opens")

    def test_high_confidence_extraction_is_not_flagged(self):
        text = "Tariffs on semiconductors rose sharply this quarter."
        hit = _hit("scraped_articles-1", text)
        sq1 = _sq("sq1", "semiconductor tariffs")
        plan = _plan(sq1)
        chunk = _chunk(hit, subquery_ids=("sq1",))
        card = build_evidence_card(chunk, plan, max_passages=1, max_chars_per_chunk=200)
        assert card.low_confidence is False


# ===================================================================== #
# 7. Identity/display fields resolve through the already-profile-resolved
#    SearchHit -- never through hit.source["title"]/["url"] directly.
# ===================================================================== #

class TestFieldIdentityNeverHardcodesRawSourceKeys:
    def test_card_identity_fields_come_from_search_hit_not_raw_source(self):
        hit = _hit(
            "scraped_articles-42",
            "Some article body text about trade.",
            heading="Real Heading From field_map",
            sourceurl="http://real.example/42",
        )
        sq1 = _sq("sq1", "trade")
        plan = _plan(sq1)
        chunk = _chunk(hit, subquery_ids=("sq1",))
        card = build_evidence_card(chunk, plan, max_passages=1, max_chars_per_chunk=200)
        assert card.doc_id == hit.doc_id == "scraped_articles-42"
        assert card.sourceurl == "http://real.example/42"
        assert card.heading == "Real Heading From field_map"
        # The raw (wrong) title/url keys stashed in hit.source must never
        # leak through -- proves the module reads hit.<field>, not hit.source[...].
        assert card.sourceurl != hit.source["url"]
        assert card.heading != hit.source["title"]

    def test_article_grain_doc_id_has_no_chunk_suffix(self):
        hit = _hit("scraped_articles-99", "Article-grain body text.", article_id=99)
        sq1 = _sq("sq1", "article body")
        plan = _plan(sq1)
        chunk = _chunk(hit, subquery_ids=("sq1",))
        card = build_evidence_card(chunk, plan, max_passages=1, max_chars_per_chunk=200)
        assert card.doc_id == "scraped_articles-99"
        assert "-0" not in card.doc_id  # no chunk_number suffix at article grain


# ===================================================================== #
# 8. doc_id / citation identity preserved through render_evidence_payload
# ===================================================================== #

class TestRenderEvidencePayloadIntegration:
    def _pack(self, chunk_texts: dict[str, str]) -> tuple[EvidencePack, dict[str, SearchHit]]:
        sq = _sq("sq1", "What is the tariff impact on semiconductor trade?")
        plan = _plan(sq)
        hits = {
            doc_id: _hit(doc_id, text, sourceurl=f"http://example.com/{doc_id}")
            for doc_id, text in chunk_texts.items()
        }
        chunks = tuple(_chunk(hit, subquery_ids=("sq1",)) for hit in hits.values())
        pack = EvidencePack(
            query_plan=plan, subquery_results=(), seeds=(), chunks=chunks, degradations=()
        )
        return pack, hits

    def test_doc_ids_unchanged_after_extraction(self):
        pack, hits = self._pack({
            "scraped_articles-1": (
                "Irrelevant weather paragraph one.\n\n"
                "Semiconductor tariff paragraph mentioning trade.\n\n"
                "Irrelevant sports paragraph two."
            ),
        })
        rendered = render_evidence_payload(pack)
        assert rendered.included_doc_ids == ("scraped_articles-1",)

    def test_extraction_reduces_rendered_text_length(self):
        long_irrelevant = " ".join(f"filler word number {i}" for i in range(200))
        text = f"Tariff trade semiconductor paragraph.\n\n{long_irrelevant}"
        pack, hits = self._pack({"scraped_articles-1": text})
        rendered = render_evidence_payload(
            pack, EvidenceRenderConfig(max_passages_per_chunk=1, max_chars_per_chunk=5000)
        )
        payload = json.loads(rendered.payload)
        rendered_text = payload["evidence_chunks"][0]["text"]
        assert len(rendered_text) < len(text)
        # At least a 40% character reduction on this broad/noisy case, per
        # plan.md T51's DONE WHEN.
        assert len(rendered_text) <= 0.6 * len(text)
        assert any("evidence_extracted" in note for note in rendered.truncation_notes)

    def test_max_total_chars_budget_still_enforced_across_multiple_hits(self):
        pack, hits = self._pack({
            "scraped_articles-1": "Trade tariff paragraph one about semiconductors.",
            "scraped_articles-2": "Trade tariff paragraph two about semiconductors.",
        })
        rendered = render_evidence_payload(
            pack, EvidenceRenderConfig(max_total_chars=10, max_passages_per_chunk=1)
        )
        # The existing max_total_chars enforcement (unchanged by this task)
        # still applies over the (now shorter) extracted text.
        assert len(rendered.included_doc_ids) <= 1
        assert any("omitted_total_char_limit" in note for note in rendered.truncation_notes)

    def test_max_chars_per_chunk_budget_still_enforced_without_fragmenting(self):
        text = (
            "Trade tariff semiconductor paragraph, first sentence here. "
            "Second sentence continues the same paragraph with more detail."
        )
        pack, hits = self._pack({"scraped_articles-1": text})
        rendered = render_evidence_payload(
            pack, EvidenceRenderConfig(max_chars_per_chunk=65, max_passages_per_chunk=1)
        )
        payload = json.loads(rendered.payload)
        rendered_text = payload["evidence_chunks"][0]["text"]
        assert len(rendered_text) <= 65
        assert rendered_text == "Trade tariff semiconductor paragraph, first sentence here."
        # Truncated to a sentence boundary inside extraction itself (a single
        # passage already fits the per-hit budget), so it surfaces as an
        # "evidence_extracted" length-reduction note rather than the outer
        # "text_truncated" note -- either way, no fragment is produced.
        assert any("evidence_extracted" in note for note in rendered.truncation_notes)

    def test_low_confidence_note_surfaced_in_render_truncations(self):
        pack, hits = self._pack({
            "scraped_articles-1": (
                "Completely unrelated content about gardening tips.\n\n"
                "More unrelated gardening content follows here."
            ),
        })
        rendered = render_evidence_payload(pack)
        assert any(
            note == "evidence_extraction:low_confidence:scraped_articles-1"
            for note in rendered.truncation_notes
        )
        # Citation identity is unaffected by the degradation note.
        assert rendered.included_doc_ids == ("scraped_articles-1",)


# ===================================================================== #
# 9. extraction_enabled feature flag (review #052 finding 1)
# ===================================================================== #

class TestExtractionEnabledFlag:
    def _pack(self, text: str) -> EvidencePack:
        sq = _sq("sq1", "What is the tariff impact on semiconductor trade?")
        plan = _plan(sq)
        hit = _hit("scraped_articles-1", text, sourceurl="http://example.com/1")
        chunk = _chunk(hit, subquery_ids=("sq1",))
        return EvidencePack(
            query_plan=plan, subquery_results=(), seeds=(), chunks=(chunk,), degradations=()
        )

    def test_disabled_renders_legacy_whole_chunk_text(self):
        text = (
            "Irrelevant weather paragraph one.\n\n"
            "Semiconductor tariff paragraph mentioning trade.\n\n"
            "Irrelevant sports paragraph two."
        )
        pack = self._pack(text)
        rendered = render_evidence_payload(pack, EvidenceRenderConfig(extraction_enabled=False))
        payload = json.loads(rendered.payload)
        assert payload["evidence_chunks"][0]["text"] == text
        assert not any("evidence_extracted" in note for note in rendered.truncation_notes)
        assert not any("low_confidence" in note for note in rendered.truncation_notes)
        assert rendered.included_doc_ids == ("scraped_articles-1",)

    def test_disabled_still_enforces_max_chars_per_chunk_legacy_style(self):
        text = "Trade tariff semiconductor paragraph that is reasonably long for one chunk."
        pack = self._pack(text)
        rendered = render_evidence_payload(
            pack, EvidenceRenderConfig(extraction_enabled=False, max_chars_per_chunk=10)
        )
        payload = json.loads(rendered.payload)
        # Legacy path is a byte-identical raw slice (no sentence-aware fit).
        assert payload["evidence_chunks"][0]["text"] == text[:10]
        assert any("text_truncated" in note for note in rendered.truncation_notes)

    def test_enabled_is_the_default_and_matches_extraction_behavior(self):
        noise_paragraphs = "\n\n".join(f"Irrelevant filler paragraph number {i}." for i in range(6))
        text = f"Tariff trade semiconductor paragraph.\n\n{noise_paragraphs}"
        pack = self._pack(text)
        default_rendered = render_evidence_payload(pack)
        explicit_rendered = render_evidence_payload(pack, EvidenceRenderConfig(extraction_enabled=True))
        assert default_rendered.payload == explicit_rendered.payload


# ===================================================================== #
# 9. Review #053 fix pass: hard budget on oversized atomic sentences,
#    late evidence surviving oversized paragraphs, diff hygiene.
# ===================================================================== #

class TestOversizedAtomicSentenceHardBudget:
    def test_build_evidence_card_never_exceeds_budget_for_oversized_sentence(self):
        # A single sentence far longer than max_chars_per_chunk, with no
        # internal sentence break at all.
        long_sentence = "Needle " + ("word " * 40) + "found here in one giant sentence."
        hit = _hit("scraped_articles-1", long_sentence)
        sq1 = _sq("sq1", "needle")
        plan = _plan(sq1)
        chunk = _chunk(hit, subquery_ids=("sq1",))
        card = build_evidence_card(chunk, plan, max_passages=1, max_chars_per_chunk=20)
        # The oversized sentence must be skipped rather than exceeding the
        # budget whole -- no passages survive, and the card degrades to the
        # same "nothing usable" shape as an empty hit.
        assert card.passages == ()
        assert card.low_confidence is True
        assert card.total_chars <= 20

    def test_render_evidence_payload_enforces_hard_cap_for_oversized_sentence(self):
        long_sentence = "Needle " + ("word " * 80) + "found here in one giant sentence."
        hit = _hit("scraped_articles-1", long_sentence)
        sq1 = _sq("sq1", "needle")
        plan = _plan(sq1)
        chunk = _chunk(hit, subquery_ids=("sq1",))
        pack = EvidencePack(plan, (), (), (chunk,), ())
        rendered = render_evidence_payload(
            pack, EvidenceRenderConfig(max_chars_per_chunk=20, max_passages_per_chunk=1)
        )
        payload = json.loads(rendered.payload)
        # No evidence chunk text may exceed the configured hard per-hit
        # character budget, even when the only candidate sentence is
        # oversized.
        for evidence_chunk in payload["evidence_chunks"]:
            assert len(evidence_chunk["text"]) <= 20


class TestLateEvidenceInOversizedParagraphSurvives:
    def test_needle_sentence_late_in_oversized_paragraph_is_selectable(self):
        # First paragraph is longer than max_chars_per_chunk, and the only
        # query-matching sentence is the last one in it. A second paragraph
        # has no matching evidence at all.
        filler = " ".join(f"Filler sentence number {i} about nothing relevant." for i in range(6))
        first_paragraph = f"{filler} Needle evidence appears only in this late sentence."
        text = f"{first_paragraph}\n\nUnrelated second paragraph with no matches."
        hit = _hit("scraped_articles-1", text)
        sq1 = _sq("sq1", "needle evidence")
        plan = _plan(sq1)
        chunk = _chunk(hit, subquery_ids=("sq1",))
        card = build_evidence_card(chunk, plan, max_passages=1, max_chars_per_chunk=60)
        assert "Needle evidence" in card.text
        assert card.low_confidence is False
        # Offsets remain exact even though the source span was split.
        for passage in card.passages:
            assert text[passage.start_offset:passage.end_offset] == passage.text

    def test_oversized_paragraph_candidates_preserve_exact_offsets(self):
        filler = " ".join(f"Sentence {i} is filler text here." for i in range(8))
        text = f"{filler} Trade tariff needle sentence at the end."
        hit = _hit("scraped_articles-1", text)
        sq1 = _sq("sq1", "trade tariff")
        plan = _plan(sq1)
        chunk = _chunk(hit, subquery_ids=("sq1",))
        card = build_evidence_card(chunk, plan, max_passages=3, max_chars_per_chunk=50)
        assert len(card.passages) > 0
        for passage in card.passages:
            assert text[passage.start_offset:passage.end_offset] == passage.text


class TestDiffHygiene:
    def test_reasoning_module_has_no_git_diff_check_failures(self):
        import subprocess

        repo_root = os.path.join(os.path.dirname(__file__), "..", "..")
        # Scoped to reasoning.py so this only asserts on the file review
        # #053 finding 3 flagged (CRLF trailing-whitespace on added lines),
        # not on unrelated dirty state elsewhere in the working tree.
        result = subprocess.run(
            ["git", "diff", "--check", "--", "backend/rag_pipeline_updated/reasoning.py"],
            cwd=repo_root,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stdout

    def test_gitattributes_declares_cr_at_eol_for_reasoning_module(self):
        repo_root = os.path.join(os.path.dirname(__file__), "..", "..")
        gitattributes_path = os.path.join(repo_root, ".gitattributes")
        assert os.path.isfile(gitattributes_path)
        with open(gitattributes_path) as f:
            content = f.read()
        assert "backend/rag_pipeline_updated/reasoning.py" in content
        assert "cr-at-eol" in content


# ===================================================================== #
# 10. Review #054 fix pass: dynamic per-hit budget (no equal-share
#     pre-division), and \n\n join-separator overhead accounted for during
#     selection so a reserved passage is never dropped by outer truncation.
# ===================================================================== #

class TestDynamicBudgetRetainsLongFittingSentence:
    def test_long_complete_sentence_within_aggregate_budget_is_retained(self):
        # With the old max_chars_per_chunk // max_passages_per_chunk
        # pre-division (512 // 3 = 170), a single relevant sentence between
        # 171 and 512 chars was skipped even though it fits the aggregate
        # hard per-hit budget.
        sentence = "Needle evidence " + ("word " * 45) + "found in this one long sentence."
        assert 171 <= len(sentence) <= 512
        hit = _hit("scraped_articles-1", sentence)
        sq1 = _sq("sq1", "needle evidence")
        plan = _plan(sq1)
        chunk = _chunk(hit, subquery_ids=("sq1",))
        card = build_evidence_card(chunk, plan, max_passages=3, max_chars_per_chunk=512)
        assert card.passages
        assert "Needle evidence" in card.text
        assert card.low_confidence is False
        assert len(card.text) <= 512

    def test_render_evidence_payload_retains_long_sentence_at_default_shaped_budget(self):
        sentence = "Needle evidence " + ("word " * 45) + "found in this one long sentence."
        assert 171 <= len(sentence) <= 512
        hit = _hit("scraped_articles-1", sentence)
        sq1 = _sq("sq1", "needle evidence")
        plan = _plan(sq1)
        chunk = _chunk(hit, subquery_ids=("sq1",))
        pack = EvidencePack(plan, (), (), (chunk,), ())
        rendered = render_evidence_payload(
            pack, EvidenceRenderConfig(max_chars_per_chunk=512, max_passages_per_chunk=3)
        )
        payload = json.loads(rendered.payload)
        assert "Needle evidence" in payload["evidence_chunks"][0]["text"]
        assert not any("low_confidence" in note for note in rendered.truncation_notes)


class TestSeparatorOverheadNeverExceedsAggregateBudget:
    def test_selection_accounts_for_join_separator_overhead(self):
        # Two paragraphs whose combined lengths fit the budget alone, but
        # would overflow it once the "\n\n" join separator between them is
        # counted -- review #054 finding 2.
        para1 = "Alpha needle evidence sentence here that is fairly long for testing."
        para2 = "Beta needle evidence sentence here that is also fairly long for testing."
        budget = len(para1) + len(para2) + 1  # 1 char short of fitting the separator too
        text = f"{para1}\n\n{para2}"
        hit = _hit("scraped_articles-1", text)
        sq1 = _sq("sq1", "needle evidence")
        plan = _plan(sq1)
        chunk = _chunk(hit, subquery_ids=("sq1",))
        card = build_evidence_card(chunk, plan, max_passages=2, max_chars_per_chunk=budget)
        assert len(card.text) <= budget
        # Only one of the two passages can fit once the separator is
        # accounted for.
        assert len(card.passages) == 1

    def test_reserved_per_subquery_passage_survives_outer_render_truncation(self):
        # Two subqueries, each with its own only-relevant paragraph. Before
        # review #054's fix, the outer per-hit truncation in
        # render_evidence_payload could silently drop the later reserved
        # passage once join-separator overhead pushed the joined text over
        # max_chars_per_chunk.
        para_a = "Tariff policy discussion sentence that is reasonably long for the test."
        para_b = "Diplomacy shipping routes sentence that is reasonably long for the test too."
        text = f"{para_a}\n\n{para_b}"
        hit = _hit("scraped_articles-1", text)
        sqA = _sq("sqA", "tariff policy")
        sqB = _sq("sqB", "diplomacy shipping")
        plan = _plan(sqA, sqB)
        chunk = _chunk(hit, subquery_ids=("sqA", "sqB"))
        pack = EvidencePack(plan, (), (), (chunk,), ())
        budget = len(para_a) + len(para_b) + 2  # exactly enough with the separator
        rendered = render_evidence_payload(
            pack, EvidenceRenderConfig(max_chars_per_chunk=budget, max_passages_per_chunk=2)
        )
        payload = json.loads(rendered.payload)
        text_out = payload["evidence_chunks"][0]["text"]
        assert "Tariff policy" in text_out
        assert "Diplomacy shipping" in text_out
        assert len(text_out) <= budget
        assert not any("text_truncated" in note for note in rendered.truncation_notes)


# ===================================================================== #
# 10. Review #055 fix pass: joint (non-greedy) reservation, and a bounded
#     broad-replay reduction/no-omission check per plan.md T51's DONE WHEN.
# ===================================================================== #

class TestJointReservationReplacesGreedy:
    def test_smaller_earlier_candidate_freed_for_later_subquerys_only_candidate(self):
        # sqA has two relevant paragraphs: p1 (all 4 terms, score 1.0, larger)
        # and p2 (2 of 4 terms, score 0.5, smaller). sqB has exactly one
        # relevant paragraph, p3. The budget fits p1 alone, p3 alone, and
        # p2+p3 together, but NOT p1+p3 together. Strict subquery-order
        # greedy reservation (pre-#055) reserves sqA's best-scoring p1 first,
        # which then makes sqB's only candidate (p3) unable to fit in either
        # round 1 or round 2 -- sqB's real, findable evidence is dropped even
        # though p2+p3 fits the exact same hard budget. The joint search must
        # not do that.
        p1 = "Tariff impact semiconductor policy discussed today extensively by officials now."
        p2 = "Tariff policy mentioned briefly today."
        p3 = "Border shipping logistics disrupted this week amid delays."
        assert len(p1) + len(p3) + 2 > 100  # p1+p3 does NOT fit the budget below
        assert len(p2) + len(p3) + 2 <= 100  # p2+p3 DOES fit
        text = f"{p1}\n\n{p2}\n\n{p3}"
        hit = _hit("scraped_articles-1", text)
        sqA = _sq("sqA", "tariff impact semiconductor policy")
        sqB = _sq("sqB", "border shipping logistics")
        plan = _plan(sqA, sqB, original_query="Q")
        chunk = _chunk(hit, subquery_ids=("sqA", "sqB"))
        card = build_evidence_card(chunk, plan, max_passages=2, max_chars_per_chunk=100)
        assert len(card.text) <= 100
        assert "Border shipping logistics" in card.text
        assert "Tariff policy mentioned briefly" in card.text
        assert "extensively by officials" not in card.text
        assert not card.low_confidence

    def test_true_budget_infeasibility_still_flags_low_confidence(self):
        # Same fixture, but max_passages=1 so only one subquery's evidence can
        # possibly fit at all -- real evidence for the other subquery exists
        # in the hit (it scores > 0.0 somewhere) but can never make it into
        # the selection under this budget. That's a genuine coverage gap
        # caused purely by the hard budget, distinct from "nothing relevant
        # was found anywhere" (review #052 finding 4) -- both must surface as
        # low_confidence (review #055 finding 10).
        p1 = "Tariff impact semiconductor policy discussed today extensively by officials now."
        p2 = "Tariff policy mentioned briefly today."
        p3 = "Border shipping logistics disrupted this week amid delays."
        text = f"{p1}\n\n{p2}\n\n{p3}"
        hit = _hit("scraped_articles-1", text)
        sqA = _sq("sqA", "tariff impact semiconductor policy")
        sqB = _sq("sqB", "border shipping logistics")
        plan = _plan(sqA, sqB, original_query="Q")
        chunk = _chunk(hit, subquery_ids=("sqA", "sqB"))
        card = build_evidence_card(chunk, plan, max_passages=1, max_chars_per_chunk=100)
        assert len(card.passages) == 1
        # Whichever subquery's evidence was kept, it scored > 0 -- this is
        # NOT the all-zero-score low_confidence case.
        assert card.passages[0].score > 0.0
        assert card.low_confidence is True


class TestReview056JointReservationFixes:
    """Regressions for review #056's two P1 findings against
    `_joint_subquery_reservation`/`_dominance_frontier`."""

    def test_one_passage_alpha_beta_gamma_vs_alpha_delta_both_covered_for_free(self):
        # Finding 1: once max_passages reservations are used up, the search
        # must keep checking later subqueries for FREE coverage (an
        # already-selected candidate that also happens to score > 0.0 for
        # them) instead of stopping early. Here a single passage can cover
        # BOTH subqueries for free (it contains "alpha", shared by both) --
        # the pre-#056 bug returned before ever testing that, so the
        # candidate that actually covers both lost a tie-break to one that
        # only covers one, and low_confidence was wrongly set.
        c1 = "Alpha beta gamma appears here for testing purposes now."
        c2 = "Alpha delta appears here for testing purposes too."
        text = f"{c1}\n\n{c2}"
        hit = _hit("scraped_articles-1", text)
        sqA = _sq("sqA", "alpha beta gamma")
        sqB = _sq("sqB", "alpha delta")
        plan = _plan(sqA, sqB, original_query="Q")
        chunk = _chunk(hit, subquery_ids=("sqA", "sqB"))
        card = build_evidence_card(chunk, plan, max_passages=1, max_chars_per_chunk=200)
        assert len(card.passages) == 1
        # C1 (score 1.0 for sqA, 0.5 for sqB via shared "alpha") covers both
        # subqueries and outscores C2 (1.0 for sqB, 0.333 for sqA) on total
        # matched score -- the correct, budget-optimal pick.
        assert "Alpha beta gamma" in card.text
        assert "Alpha delta" not in card.text
        assert card.passages[0].matched_subquery_ids == ("sqA", "sqB")
        # Both subqueries are genuinely covered by this one passage -- not
        # a budget-caused coverage gap.
        assert card.low_confidence is False

    def test_sixth_lowest_scoring_candidate_is_the_only_one_that_fits_jointly(self):
        # Finding 2: capping each subquery's candidate list to its top 5 by
        # score could discard a short, low-scoring 6th candidate that is the
        # ONLY one able to fit jointly alongside another subquery's
        # reservation. sqA has 5 long, high-scoring decoy passages (c1-c5,
        # score 1.0 each) plus one short, low-scoring passage (c6, score
        # 0.2) that alone is small enough to coexist with sqB's only
        # passage under the budget; none of c1-c5 are. The dominance
        # frontier must keep c6 regardless of its score rank, because
        # nothing shorter dominates it.
        c1 = "Kappa lambda mu nu xi appear together in this rather long decoy sentence number one here."
        c2 = "Kappa lambda mu nu xi appear together in this rather long decoy sentence number two here."
        c3 = "Kappa lambda mu nu xi appear together in this rather long decoy sentence number three."
        c4 = "Kappa lambda mu nu xi appear together in this rather long decoy sentence number four."
        c5 = "Kappa lambda mu nu xi appear together in this rather long decoy sentence number five."
        c6 = "Kappa mentioned briefly."
        sqb_text = "Pi rho covered here today."
        text = "\n\n".join([c1, c2, c3, c4, c5, c6, sqb_text])
        budget = 90
        for candidate in (c1, c2, c3, c4, c5, c6, sqb_text):
            assert len(candidate) <= budget
        assert len(c1) + len(sqb_text) + 2 > budget  # every decoy overflows jointly with sqB
        assert len(c6) + len(sqb_text) + 2 <= budget  # only c6 fits jointly with sqB
        hit = _hit("scraped_articles-1", text)
        sqA = _sq("sqA", "kappa lambda mu nu xi")
        sqB = _sq("sqB", "pi rho")
        plan = _plan(sqA, sqB, original_query="Q")
        chunk = _chunk(hit, subquery_ids=("sqA", "sqB"))
        card = build_evidence_card(chunk, plan, max_passages=2, max_chars_per_chunk=budget)
        assert len(card.text) <= budget
        assert "Kappa mentioned briefly" in card.text
        assert "Pi rho covered here today" in card.text
        # None of the long decoys made it in -- c6 was correctly preferred
        # once identified as the only feasible partner for sqB's evidence.
        for decoy in (c1, c2, c3, c4, c5):
            assert decoy not in card.text
        assert not card.low_confidence


class TestReview057JointDominanceFrontierFix:
    """Regression for review #057 finding 1: the review #056 dominance
    frontier compared candidates using only their OWN subquery's scalar
    score, so a candidate that scored lower for its own subquery but
    uniquely provided FREE joint coverage of a second subquery could be
    pruned from BOTH subqueries' ranked lists before the joint search ever
    saw it -- silently losing a strictly higher-coverage solution."""

    def test_one_longer_jointly_covering_candidate_beats_two_single_subquery_shorter_ones(self):
        # SA and SB each fully match (score 1.0) their own two-term
        # subquery and are short. L is longer, and scores only 0.5 against
        # EACH subquery (it contains one of the two terms per subquery) --
        # strictly worse than SA/SB on every individual scalar comparison,
        # so the old per-subquery scalar dominance frontier dropped L from
        # both sqA's and sqB's ranked candidate lists entirely. But L is
        # the only candidate that jointly covers BOTH subqueries from a
        # single reserved slot, which strictly beats covering only one
        # subquery -- the correct pick under a one-slot budget.
        sa_text = "Alpha gamma both fully covered in this short candidate sentence now."
        sb_text = "Beta delta both fully covered in this short candidate sentence too."
        l_text = (
            "Alpha and beta values appear together within this longer combined "
            "passage right here for testing purposes today so it stays bigger."
        )
        assert len(l_text) > len(sa_text)
        assert len(l_text) > len(sb_text)
        text = "\n\n".join([sa_text, sb_text, l_text])
        hit = _hit("scraped_articles-1", text)
        sqA = _sq("sqA", "alpha gamma")
        sqB = _sq("sqB", "beta delta")
        plan = _plan(sqA, sqB, original_query="Q")
        chunk = _chunk(hit, subquery_ids=("sqA", "sqB"))
        card = build_evidence_card(chunk, plan, max_passages=1, max_chars_per_chunk=500)
        assert len(card.passages) == 1
        assert "longer combined passage" in card.text
        assert sa_text not in card.text
        assert sb_text not in card.text
        assert card.passages[0].matched_subquery_ids == ("sqA", "sqB")
        assert card.low_confidence is False


def _build_tiebreak_card_text() -> tuple[str, bool, tuple[tuple[str, ...], ...]]:
    """Module-level helper (review #057 finding 2 regression) invoked both
    in-process and from a subprocess with a fixed ``PYTHONHASHSEED``, so its
    result can be compared across seeds. Builds several subqueries whose
    matched scores are non-terminating binary fractions (thirds/sevenths)
    specifically so that summing them in a different order -- as the old
    ``total_score`` did by iterating a raw ``frozenset`` of subquery ids --
    can change the float result and flip which tied-coverage solution wins.
    """
    sq_defs = [
        ("sqA", "a1 a2 a3", "a1 a2 b1"),
        ("sqB", "b1 b2 b3", "a1 b1 b2"),
        ("sqC", "c1 c2 c3", "c1 c2 c3"),
        ("sqD", "d1 d2 d3", "a1 b1 d1 d2"),
        ("sqE", "e1 e2 e3", "a1 b1 e1"),
    ]
    subqueries = [_sq(sid, question) for sid, question, _ in sq_defs]
    plan = _plan(*subqueries, original_query="Q")
    passage_bodies = [body for _, _, body in sq_defs]
    text = "\n\n".join(
        f"{body} filler words padding sentence number {i} here for length." for i, body in enumerate(passage_bodies)
    )
    hit = _hit("scraped_articles-1", text)
    chunk = _chunk(hit, subquery_ids=tuple(sid for sid, _, _ in sq_defs))
    card = build_evidence_card(chunk, plan, max_passages=3, max_chars_per_chunk=1000)
    return card.text, card.low_confidence, tuple(p.matched_subquery_ids for p in card.passages)


class TestReview057DeterministicTieBreak:
    """Regression for review #057 finding 2: `total_score` summed matched
    scores by iterating the `covered` frozenset directly, whose order
    depends on `PYTHONHASHSEED`; since float addition is not associative,
    equal-coverage alternatives with close fractional scores could compare
    differently -- and select a different final passage -- across process
    invocations. Runs the same scenario in fresh subprocesses under several
    different hash seeds and asserts byte-identical output."""

    def test_selection_identical_across_pythonhashseed_values(self):
        import subprocess
        import sys as _sys

        backend_dir = os.path.join(os.path.dirname(__file__), "..")
        script = (
            "import sys; sys.path.insert(0, %r); "
            "from tests.test_evidence_extractor import _build_tiebreak_card_text; "
            "import json; print(json.dumps(_build_tiebreak_card_text()))"
        ) % backend_dir

        outputs = []
        for seed in ("0", "1", "9999"):
            env = dict(os.environ, PYTHONHASHSEED=seed)
            result = subprocess.run(
                [_sys.executable, "-c", script],
                cwd=backend_dir,
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
            )
            assert result.returncode == 0, result.stderr
            outputs.append(json.loads(result.stdout.strip().splitlines()[-1]))

        first = outputs[0]
        for other in outputs[1:]:
            assert other == first


class TestBroadReplayEvidenceReduction:
    """Bounded offline replay across several representative broad cases,
    per plan.md T51's DONE WHEN: >=40% aggregate evidence-character
    reduction against a frozen whole-chunk baseline (extraction disabled,
    an unbounded budget so nothing is legacy-truncated), with every case's
    expected/relevant evidence still present in the extracted text (no
    material omission)."""

    @staticmethod
    def _filler(topic: str, n: int) -> str:
        return " ".join(f"unrelated {topic} filler word number {i}" for i in range(n))

    def _case(self, doc_id: str, subqueries: tuple[Subquery, ...], text: str) -> tuple[QueryPlan, EvidencePack]:
        plan = _plan(*subqueries, original_query="Q")
        hit = _hit(doc_id, text, sourceurl=f"http://example.com/{doc_id}")
        chunk = _chunk(hit, subquery_ids=tuple(sq.id for sq in subqueries))
        pack = EvidencePack(plan, (), (), (chunk,), ())
        return plan, pack

    def _cases(self) -> list[tuple[str, EvidencePack, tuple[str, ...]]]:
        cases: list[tuple[str, EvidencePack, tuple[str, ...]]] = []

        # Case 1: single subquery, needle sentence up front, long noise tail.
        needle = "Tariffs on semiconductor exports rose sharply this quarter amid trade tensions."
        text = f"{needle}\n\n{self._filler('weather', 120)}"
        sq = _sq("sq1", "semiconductor tariff exports")
        _, pack = self._case("scraped_articles-1", (sq,), text)
        cases.append(("needle-first", pack, (needle,)))

        # Case 2: single subquery, needle buried in the middle of noise.
        needle = "Diplomatic talks over shipping routes made unexpected progress this week."
        text = f"{self._filler('sports', 60)}\n\n{needle}\n\n{self._filler('finance', 60)}"
        sq = _sq("sq2", "diplomatic shipping route talks")
        _, pack = self._case("scraped_articles-2", (sq,), text)
        cases.append(("needle-buried", pack, (needle,)))

        # Case 3: two subqueries, two distinct needles, noise between them.
        needle_a = "Central bank policy rates were held steady amid inflation concerns."
        needle_b = "Election oversight bodies certified the results without incident."
        text = (
            f"{self._filler('gardening', 40)}\n\n"
            f"{needle_a}\n\n"
            f"{self._filler('celebrity', 40)}\n\n"
            f"{needle_b}\n\n"
            f"{self._filler('travel', 40)}"
        )
        sqA = _sq("sqA", "central bank policy rates inflation")
        sqB = _sq("sqB", "election oversight certified results")
        _, pack = self._case("scraped_articles-3", (sqA, sqB), text)
        cases.append(("two-needles", pack, (needle_a, needle_b)))

        # Case 4: relevance carried only by expected_evidence, not the
        # question text itself (review #052 finding 3's expected_evidence
        # scoring).
        needle = "Satellite imagery confirmed troop movements near the border checkpoint."
        text = f"{self._filler('recipe', 80)}\n\n{needle}\n\n{self._filler('sport', 80)}"
        sq = _sq(
            "sq4",
            "recent developments",
            expected_evidence=("satellite imagery troop movements border checkpoint",),
        )
        _, pack = self._case("scraped_articles-4", (sq,), text)
        cases.append(("expected-evidence-only", pack, (needle,)))

        # Case 5: large realistic article body (~3000 chars of noise), one
        # relevant needle sentence near the end.
        needle = "Regulators fined the bank for currency reporting violations uncovered in the audit."
        text = f"{self._filler('history', 260)}\n\n{needle}"
        sq = _sq("sq5", "bank currency reporting violations audit")
        _, pack = self._case("scraped_articles-5", (sq,), text)
        cases.append(("large-article-tail-needle", pack, (needle,)))

        return cases

    def test_broad_replay_reduces_characters_and_keeps_expected_evidence(self):
        baseline_config = EvidenceRenderConfig(extraction_enabled=False, max_chars_per_chunk=1_000_000)
        enabled_config = EvidenceRenderConfig()  # defaults: extraction on

        total_baseline_chars = 0
        total_enabled_chars = 0
        per_case_report: list[str] = []

        for name, pack, needles in self._cases():
            baseline = render_evidence_payload(pack, baseline_config)
            enabled = render_evidence_payload(pack, enabled_config)
            baseline_text = json.loads(baseline.payload)["evidence_chunks"][0]["text"]
            enabled_text = json.loads(enabled.payload)["evidence_chunks"][0]["text"]

            total_baseline_chars += len(baseline_text)
            total_enabled_chars += len(enabled_text)
            per_case_report.append(
                f"{name}: baseline={len(baseline_text)} enabled={len(enabled_text)}"
            )

            # No material omission: every expected/relevant needle for this
            # case survives extraction verbatim.
            for needle in needles:
                assert needle in enabled_text, (
                    f"case {name!r} dropped expected evidence: {needle!r}\n"
                    + "\n".join(per_case_report)
                )
            # Citation identity/doc_id is unaffected by extraction.
            assert enabled.included_doc_ids == baseline.included_doc_ids

        reduction = 1 - (total_enabled_chars / total_baseline_chars)
        assert reduction >= 0.40, (
            f"aggregate reduction {reduction:.2%} below the 40% DONE WHEN floor\n"
            + "\n".join(per_case_report)
        )
