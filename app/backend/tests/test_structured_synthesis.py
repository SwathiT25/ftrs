"""T54 compact structured synthesis tests; all fixtures are offline."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import replace

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

from rag_pipeline_updated.contracts import AnalysisBranch
from rag_pipeline_updated.reasoning import (
    AnswerParagraph,
    AnswerSection,
    Citation,
    EvidenceReasoner,
    EvidenceRenderConfig,
    PromptBudget,
    ReasoningConfig,
    ReasoningValidationError,
    StructuredAnswer,
    _best_effort_synthesis_draft,
    answer_draft_to_dict,
    build_synthesis_payload,
    normalize_structured_answer,
    render_structured_answer,
    render_evidence_payload,
)
from rag_pipeline_updated.specialist_reasoning import (
    SpecialistClaim,
    SpecialistClaimMemo,
    SpecialistMemo,
    SpecialistReasoningResult,
)
from test_citation_doc_id import (
    _chunk_hit,
    _evidence_chunk,
    _load_linkify_citations,
    _make_plan,
    _make_subquery,
    _pack,
)


def _two_branch_pack(*, second_text: str = "Second branch evidence."):
    base = _make_plan(_make_subquery("sq1"))
    branches = (
        AnalysisBranch("branch_a", "CRITICAL", (_make_subquery("sq1"),)),
        AnalysisBranch("branch_b", "HIGH", (_make_subquery("sq2"),)),
    )
    plan = replace(base, analysis_branches=branches, suggested_retrieval_order=("sq1", "sq2"))
    first = _chunk_hit(101)
    second = _chunk_hit(102)
    second = replace(second, chunk_text=second_text)
    return _pack(
        plan,
        (
            _evidence_chunk(first, subquery_ids=("sq1",)),
            _evidence_chunk(second, subquery_ids=("sq2",)),
        ),
    ), first, second


def _structured_payload(*, first_doc_id: str, second_doc_id: str | None = None) -> str:
    ids = [first_doc_id] + ([second_doc_id] if second_doc_id else [])
    return json.dumps(
        {
            "sections": [
                {
                    "heading": "Answer",
                    "paragraphs": [
                        {
                            "text": "Observed fact [C99].",
                            "doc_ids": ids,
                            "is_inference": False,
                            "confidence": "high",
                        }
                    ],
                }
            ],
            "limitations": [],
            "covered_branch_ids": ["branch_a"],
            "unsupported_branch_ids": ["branch_b"],
        }
    )


def _shared_source_pack():
    evidence, first, second = _two_branch_pack()
    second = replace(second, sourceurl=first.sourceurl)
    return _pack(
        evidence.query_plan,
        (
            replace(evidence.chunks[0], hit=first),
            replace(evidence.chunks[1], hit=second),
        ),
    ), first, second


def _reasoner_config(**overrides) -> ReasoningConfig:
    values = {
        "endpoint": "http://offline",
        "model": "offline",
        "specialist_reasoning": False,
    }
    values.update(overrides)
    return ReasoningConfig(**values)


def test_schema_runtime_values_normalize_to_immutable_contracts():
    paragraph = AnswerParagraph("Fact", ["doc-1"], confidence="medium")
    section = AnswerSection("Facts", [paragraph])
    answer = StructuredAnswer([section], ["limited"], ["branch_a"], ["branch_b"])
    assert paragraph.doc_ids == ("doc-1",)
    assert section.paragraphs == (paragraph,)
    assert answer.to_dict()["sections"][0]["paragraphs"][0]["confidence"] == "medium"
    with pytest.raises(ReasoningValidationError):
        AnswerParagraph("Fact", ["doc-1"], confidence="certain")
    with pytest.raises(ReasoningValidationError):
        StructuredAnswer([], [], ["branch_a"], ["branch_a"])


def test_structured_normalization_drops_unknown_doc_ids_and_stray_markers():
    evidence, first, _ = _two_branch_pack()
    raw = _structured_payload(first_doc_id=first.doc_id, second_doc_id="not-supplied")
    normalized = normalize_structured_answer(
        raw, evidence, allowed_doc_ids=(first.doc_id,)
    )
    paragraph = normalized.sections[0].paragraphs[0]
    assert paragraph.doc_ids == (first.doc_id,)
    assert "[C99]" not in paragraph.text
    assert any("unsupported_doc_id_dropped" in item for item in normalized.limitations)


def test_structured_normalization_drops_uncitable_paragraph_and_preserves_limitation():
    evidence, _, _ = _two_branch_pack()
    raw = _structured_payload(first_doc_id="unknown-doc")
    normalized = normalize_structured_answer(raw, evidence, allowed_doc_ids=())
    assert normalized.sections == ()
    assert any("unsupported_paragraph_dropped" in item for item in normalized.limitations)
    assert normalized.unsupported_branch_ids == ("branch_a", "branch_b")


def test_branch_coverage_is_evidence_bounded_and_missing_status_is_limited():
    evidence, first, _ = _two_branch_pack()
    raw = json.dumps(
        {
            "sections": [
                {
                    "heading": "Answer",
                    "paragraphs": [
                        {
                            "text": "Only branch A is supported.",
                            "doc_ids": [first.doc_id],
                        }
                    ],
                }
            ],
            "limitations": [],
            "covered_branch_ids": ["branch_a", "branch_b"],
            "unsupported_branch_ids": [],
        }
    )
    normalized = normalize_structured_answer(raw, evidence)
    assert normalized.covered_branch_ids == ("branch_a",)
    assert normalized.unsupported_branch_ids == ("branch_b",)
    assert any("branch_without_evidence:branch_b" in item for item in normalized.limitations)
    draft = render_structured_answer(normalized, evidence)
    assert draft.covered_subqueries == ("sq1",)
    assert draft.unsupported_subqueries == ("sq2",)


def test_structured_citations_are_assigned_from_paragraph_doc_ids():
    evidence, first, second = _two_branch_pack()
    raw = json.dumps(
        {
            "sections": [
                {
                    "heading": "Facts",
                    "paragraphs": [
                        {"text": "First fact.", "doc_ids": [first.doc_id]},
                        {"text": "Second fact.", "doc_ids": [second.doc_id]},
                    ],
                }
            ],
            "limitations": [],
            "covered_branch_ids": ["branch_a", "branch_b"],
            "unsupported_branch_ids": [],
        }
    )
    normalized = normalize_structured_answer(raw, evidence)
    draft = render_structured_answer(normalized, evidence)
    assert "[C1]" in draft.answer_markdown and "[C2]" in draft.answer_markdown
    assert "C99" not in draft.answer_markdown
    assert draft.citations[0].doc_ids == (first.doc_id,)
    assert draft.citations[1].doc_ids == (second.doc_id,)


def test_structured_citations_group_same_source_url_and_stay_continuous():
    evidence, first, second = _shared_source_pack()
    raw = json.dumps(
        {
            "sections": [
                {
                    "heading": "Facts",
                    "paragraphs": [
                        {"text": "First fact [C9].", "doc_ids": [first.doc_id]},
                        {"text": "Second fact.", "doc_ids": [second.doc_id]},
                    ],
                }
            ],
            "limitations": [],
            "covered_branch_ids": ["branch_a", "branch_b"],
            "unsupported_branch_ids": [],
        }
    )
    normalized = normalize_structured_answer(raw, evidence)
    draft = render_structured_answer(normalized, evidence)
    assert draft.answer_markdown.count("[C1]") == 2
    assert "[C9]" not in draft.answer_markdown
    assert draft.citations == (
        # Both evidence IDs resolve to one source URL and one frontend marker.
        Citation(marker="C1", doc_ids=(first.doc_id, second.doc_id)),
    )


def test_structured_mode_rejects_unknown_ids_and_degrades_unsupported_paragraphs():
    evidence, first, second = _two_branch_pack()
    raw = json.dumps(
        {
            "sections": [
                {
                    "heading": "Answer",
                    "paragraphs": [
                        {
                            "text": "Unsupported [C3] scraped_articles-999-0000.",
                            "doc_ids": [],
                        },
                        {
                            "text": "Supported fact.",
                            "doc_ids": ["not-supplied", first.doc_id],
                        },
                        {"text": "Second supported fact.", "doc_ids": [second.doc_id]},
                    ],
                }
            ],
            "limitations": [],
            "covered_branch_ids": ["branch_a"],
            "unsupported_branch_ids": ["branch_b"],
        }
    )
    normalized = normalize_structured_answer(raw, evidence)
    assert len(normalized.sections) == 1
    assert len(normalized.sections[0].paragraphs) == 2
    paragraph = normalized.sections[0].paragraphs[0]
    assert paragraph.text == "Supported fact."
    assert paragraph.doc_ids == (first.doc_id,)
    assert any("unsupported_paragraph_dropped" in item for item in normalized.limitations)
    assert any("unsupported_doc_id_dropped:not-supplied" in item for item in normalized.limitations)
    draft = render_structured_answer(normalized, evidence)
    assert draft.answer_markdown == (
        "## Answer\n\nSupported fact. [C1]\n\nSecond supported fact. [C2]"
    )
    assert draft.citations[0].doc_ids == (first.doc_id,)
    assert draft.citations[1].doc_ids == (second.doc_id,)


def test_structured_stray_markers_and_raw_ids_are_removed_without_citation_fabrication():
    evidence, first, _ = _two_branch_pack()
    raw = {
        "sections": [
            {
                "heading": "Answer",
                "paragraphs": [
                    {
                        "text": f"Supported [C3] {first.doc_id}.",
                        "doc_ids": [first.doc_id],
                    },
                    {
                        "text": "No evidence [C4] scraped_articles-999-0000.",
                        "doc_ids": [],
                    },
                ],
            }
        ],
        "limitations": [],
        "covered_branch_ids": ["branch_a"],
        "unsupported_branch_ids": ["branch_b"],
    }
    normalized = normalize_structured_answer(raw, evidence)
    draft = render_structured_answer(normalized, evidence)
    assert draft.answer_markdown == "## Answer\n\nSupported. [C1]"
    assert "[C3]" not in draft.answer_markdown
    assert first.doc_id not in draft.answer_markdown
    assert draft.citations == (Citation("C1", (first.doc_id,)),)
    assert any("unsupported_paragraph_dropped" in item for item in normalized.limitations)


def test_structured_render_keeps_frontend_citation_payload_compatible():
    evidence, first, _ = _two_branch_pack()
    answer = StructuredAnswer(
        sections=(AnswerSection("Answer", (AnswerParagraph("Fact", (first.doc_id,)),)),),
        covered_branch_ids=("branch_a",),
        unsupported_branch_ids=("branch_b",),
    )
    draft = render_structured_answer(answer, evidence)
    payload = answer_draft_to_dict(draft)
    assert set(payload) == {
        "answer_markdown",
        "citations",
        "limitations",
        "covered_subqueries",
        "unsupported_subqueries",
    }
    assert payload["citations"] == [{"marker": "C1", "doc_ids": [first.doc_id]}]
    linked, frontend_citations = _load_linkify_citations()(draft, evidence)
    assert f"[C1]({first.sourceurl})" in linked
    assert frontend_citations[0].id == "C1"
    assert frontend_citations[0].url == first.sourceurl


def test_structured_rollout_flag_reaches_reasoner_and_uses_only_structured_format():
    evidence, first, _ = _two_branch_pack()
    structured_raw = json.dumps(
        {
            "sections": [
                {
                    "heading": "Answer",
                    "paragraphs": [{"text": "Fact.", "doc_ids": [first.doc_id]}],
                }
            ],
            "limitations": [],
            "covered_branch_ids": ["branch_a"],
            "unsupported_branch_ids": ["branch_b"],
        }
    )
    reasoner = EvidenceReasoner(
        _reasoner_config(structured_doc_id_citations_enabled=True),
        synthesizer=lambda payload: structured_raw,
    )
    answer = reasoner.answer(evidence)
    assert answer.draft.answer_markdown.endswith("Fact. [C1]")
    assert answer.draft.citations[0].doc_ids == (first.doc_id,)
    assert reasoner.config.structured_doc_id_citations_enabled is True

    legacy_raw = json.dumps(
        {
            "answer_markdown": "Legacy fact [C1].",
            "citations": [{"marker": "C1", "doc_ids": [first.doc_id]}],
            "limitations": [],
            "covered_subqueries": ["sq1"],
            "unsupported_subqueries": ["sq2"],
        }
    )
    strict_fallback = EvidenceReasoner(
        _reasoner_config(structured_doc_id_citations_enabled=True),
        synthesizer=lambda payload: legacy_raw,
    ).answer(evidence)
    assert strict_fallback.draft.citations == ()
    assert strict_fallback.draft.answer_markdown == (
        "The final synthesizer returned an invalid structured answer."
    )
    assert strict_fallback.draft.limitations == ("synthesis:structured_answer_invalid",)


def test_structured_disabled_preserves_legacy_marker_parser_and_legacy_rollback():
    evidence, first, _ = _two_branch_pack()
    legacy_raw = json.dumps(
        {
            "answer_markdown": "Legacy fact [C1].",
            "citations": [{"marker": "C1", "doc_ids": [first.doc_id]}],
            "limitations": [],
            "covered_subqueries": ["sq1"],
            "unsupported_subqueries": ["sq2"],
        }
    )
    legacy_reasoner = EvidenceReasoner(
        _reasoner_config(structured_doc_id_citations_enabled=False),
        synthesizer=lambda payload: legacy_raw,
    )
    legacy_answer = legacy_reasoner.answer(evidence)
    assert legacy_answer.draft.answer_markdown == "Legacy fact [C1]."
    assert legacy_answer.draft.citations[0].doc_ids == (first.doc_id,)

    disabled = _best_effort_synthesis_draft(
        legacy_raw,
        evidence,
        allowed_doc_ids=(first.doc_id,),
        structured_doc_id_citations_enabled=False,
        legacy_marker_parser_enabled=False,
    )
    assert disabled.citations == ()
    assert disabled.limitations == ("synthesis:legacy_marker_parser_disabled",)


def test_citation_rollout_environment_flags_are_independent(monkeypatch):
    from news_backend.services.env_config import app_config_from_env

    monkeypatch.delenv("RAG_STRUCTURED_DOC_ID_CITATIONS_ENABLED", raising=False)
    monkeypatch.delenv("RAG_LEGACY_MARKER_PARSER_ENABLED", raising=False)
    defaults = app_config_from_env()
    assert defaults.structured_doc_id_citations_enabled is False
    assert defaults.legacy_marker_parser_enabled is True

    monkeypatch.setenv("RAG_STRUCTURED_DOC_ID_CITATIONS_ENABLED", "true")
    monkeypatch.setenv("RAG_LEGACY_MARKER_PARSER_ENABLED", "false")
    configured = app_config_from_env()
    assert configured.structured_doc_id_citations_enabled is True
    assert configured.legacy_marker_parser_enabled is False


def test_budget_uses_existing_evidence_knob_and_is_repeatable():
    config = EvidenceRenderConfig(max_total_chars=321)
    budget = PromptBudget.from_render_config(config)
    assert budget.max_evidence_chars == 321
    assert budget.max_total_chars >= 321
    with pytest.raises(ValueError):
        PromptBudget(max_total_chars=10, max_evidence_chars=11)

    evidence, _, _ = _two_branch_pack()
    custom = PromptBudget(max_total_chars=6_000, max_evidence_chars=900, max_claim_chars=900, max_history_chars=300)
    first = build_synthesis_payload(evidence, config, budget=custom)
    second = build_synthesis_payload(evidence, config, budget=custom)
    assert first.payload == second.payload
    assert len(first.payload) <= custom.max_total_chars
    assert len(json.loads(first.payload)["evidence_cards"]) <= 2


def test_compact_payload_omits_verbose_plan_and_reduces_prior_payload():
    evidence, _, _ = _two_branch_pack(second_text="A long second branch passage. " * 40)
    config = EvidenceRenderConfig(max_total_chars=10_000, max_chars_per_chunk=3_000)
    prior = render_evidence_payload(evidence, config)
    compact = build_synthesis_payload(evidence, config)
    payload = json.loads(compact.payload)
    assert len(compact.payload) < len(prior.payload)
    assert "evidence_cards" in payload
    assert "evidence_chunks" not in payload
    assert "scenario_matrix" not in payload
    assert "query_plan" not in payload
    assert all("passages" in card for card in payload["evidence_cards"])


def test_structured_claims_are_untrusted_and_legacy_memo_path_is_lossless():
    evidence, _, _ = _two_branch_pack()
    structured_result = SpecialistReasoningResult(
        memos=(
            SpecialistClaimMemo(
                "facts_timeline",
                (
                    SpecialistClaim(
                        "claim-1", "The event occurred.", ("scraped_articles-101-0000",),
                        confidence="high", branch_ids=("branch_a",), time_scope="current",
                    ),
                ),
                (),
                (),
            ),
        )
    )
    payload = json.loads(build_synthesis_payload(evidence, specialist_result=structured_result).payload)
    assistance = payload["specialist_analytical_assistance"]
    assert assistance["trust_status"].startswith("UNTRUSTED")
    assert assistance["claims"][0]["supporting_doc_ids"] == ["scraped_articles-101-0000"]
    assert "evidence" not in assistance["claims"][0]

    legacy = SpecialistReasoningResult(
        memos=(
            SpecialistMemo(
                "facts_timeline", "legacy analysis", ("sq1",), ("scraped_articles-101-0000",),
                (), ("cross branch note",),
            ),
        )
    )
    legacy_payload = json.loads(build_synthesis_payload(evidence, specialist_result=legacy).payload)
    assert legacy_payload["specialist_analytical_assistance"]["memos"][0]["cross_branch_implications"] == [
        "cross branch note"
    ]


def test_legacy_synthesis_response_remains_compatible():
    evidence, first, _ = _two_branch_pack()
    raw = json.dumps(
        {
            "answer_markdown": "Legacy answer [C1].",
            "citations": [{"marker": "C1", "doc_ids": [first.doc_id]}],
            "limitations": [],
            "covered_subqueries": ["sq1"],
            "unsupported_subqueries": ["sq2"],
        }
    )
    captured: list[dict] = []

    def synthesize(payload: str) -> str:
        captured.append(json.loads(payload))
        return raw

    answer = EvidenceReasoner(synthesizer=synthesize).answer(evidence)
    assert answer.draft.answer_markdown == "Legacy answer [C1]."
    assert answer.draft.citations[0].doc_ids == (first.doc_id,)
    assert "evidence_cards" in captured[0]


def test_public_reasoner_renders_structured_response_as_cited_answer():
    evidence, first, _ = _two_branch_pack()
    raw = json.dumps(
        {
            "sections": [
                {
                    "heading": "Answer",
                    "paragraphs": [{"text": "Structured fact.", "doc_ids": [first.doc_id]}],
                }
            ],
            "limitations": [],
            "covered_branch_ids": ["branch_a"],
            "unsupported_branch_ids": ["branch_b"],
        }
    )
    answer = EvidenceReasoner(synthesizer=lambda payload: raw).answer(evidence)
    assert "Structured fact. [C1]" in answer.text
    assert answer.draft.citations[0].doc_ids == (first.doc_id,)
    assert answer.draft.unsupported_subqueries == ("sq2",)
