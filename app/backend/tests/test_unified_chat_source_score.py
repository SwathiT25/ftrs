"""Per-citation source score (unified_chat/source_score.py) and its place in the public citation."""
from datetime import datetime, timezone

import pytest

from unified_chat.citations import build_registry, validate_and_render
from unified_chat.contracts import EvidenceItem, TimestampPrecision
from unified_chat.source_score import corroborating_outlets, score


def _news(n, domain, relevance, trusted=False):
    return EvidenceItem(id=f"N-{n:03d}", source="news", native_id=f"scraped_articles:{n}", title=f"t{n}",
                        url=f"https://{domain}/{n}", published_at=datetime(2026, 10, 1, tzinfo=timezone.utc),
                        timestamp_precision=TimestampPrecision.VERIFIED, subquery_id="q1",
                        metadata={"source_domain": domain, "relevance": relevance, "trusted": trusted})


def _social(n, relevance, author="a"):
    return EvidenceItem(id=f"S-{n:03d}", source="social", native_id=f"twitter_posts:{n}",
                        timestamp_precision=TimestampPrecision.VERIFIED, subquery_id="q1",
                        published_at=datetime(2026, 10, 1, tzinfo=timezone.utc),
                        metadata={"platform": "twitter", "author": author, "relevance": relevance, "trusted": True})


def test_trusted_weak_match_cannot_outrank_untrusted_strong_match():
    weak_trusted = score(_news(1, "satp.org", 0.05, trusted=True))
    strong_other = score(_news(2, "example.com", 0.95))
    assert weak_trusted["value"] < strong_other["value"]
    assert weak_trusted["band"] == "low" and weak_trusted["trusted"] is True


@pytest.mark.parametrize("outlets, expected", [(1, 0.82), (2, 0.90), (3, 0.97), (5, 0.97)])
def test_trusted_news_score_with_corroboration(outlets, expected):
    assert score(_news(1, "satp.org", 0.96, trusted=True), outlets)["value"] == expected


def test_other_news_is_down_weighted_but_stays_in_range():
    result = score(_news(1, "example.com", 1.0), 3)
    assert result["value"] == round(0.6 ** 0.25, 2) and result["trusted"] is False


def test_social_score_is_relevance_only():
    result = score(_social(1, 0.83), 3)
    assert result == {"value": 0.83, "band": "high", "relevance": 0.83, "trusted": True, "outlets": None}


@pytest.mark.parametrize("relevance", [None, "0.9", float("nan"), True])
def test_no_reranker_score_means_no_score(relevance):
    assert score(_news(1, "example.com", relevance)) is None


def test_corroboration_counts_distinct_outlets_per_sentence():
    items = {i.id: i for i in (_news(1, "a.com", 0.9), _news(2, "a.com", 0.9), _news(3, "b.com", 0.9), _news(4, "c.com", 0.9))}
    answer = "Clashes were reported [N-001][N-002]. Five died [N-001][N-003][N-004].\nTalks stalled [N-002]."
    assert corroborating_outlets(answer, items) == {"N-001": 3, "N-002": 1, "N-003": 3, "N-004": 3}


def test_grouped_markers_count_and_social_does_not_corroborate_news():
    items = {i.id: i for i in (_news(1, "a.com", 0.9), _news(3, "b.com", 0.9), _social(1, 0.9), _social(2, 0.9, author="b"))}
    answer = "Five died [N-001, S-001, S-002]. Officials confirmed it [N-001][N-003]."
    assert corroborating_outlets(answer, items) == {"N-001": 2, "S-001": 2, "S-002": 2, "N-003": 2}


def test_live_answer_citations_carry_scores():
    from unified_chat.synthesis import _answer_citations

    registry = build_registry([_news(1, "satp.org", 0.96, trusted=True), _social(1, 0.7)], "hybrid")
    citations = _answer_citations("Attack reported [N-001, S-001].", registry)
    assert [(c["id"], c["score"]["value"]) for c in citations] == [("N-001", 0.82), ("S-001", 0.7)]


def test_public_citation_carries_the_score(monkeypatch):
    monkeypatch.setenv("UNIFIED_CHAT_SOURCE_SCORE_DISPLAY", "score")
    items = [_news(1, "satp.org", 0.96, trusted=True), _news(2, "example.com", None), _social(1, 0.7)]
    registry = build_registry(items, "hybrid")
    rendered = validate_and_render("Attack confirmed [N-001][N-002]. Posts agree [S-001].", ["N-001", "N-002", "S-001"], registry)
    assert rendered is not None
    by_id = {c["id"]: c["score"] for c in rendered[1]}
    assert by_id["N-001"] == {"value": 0.90, "band": "high", "relevance": 0.96, "trusted": True, "outlets": 2,
                              "display": "score"}
    assert by_id["N-002"] is None
    assert by_id["S-001"]["value"] == 0.7


# --- display: number or colour (UNIFIED_CHAT_SOURCE_SCORE_DISPLAY) -----------------------------------------

from unified_chat.source_score import scores_for, with_display  # noqa: E402


def _colours(items, answer):
    return {k: (v or {}).get("colour") for k, v in scores_for(answer, [i.id for i in items], {i.id: i for i in items}).items()}


def test_relevance_colour_is_the_fallback_of_the_default_support_display(monkeypatch):
    monkeypatch.delenv("UNIFIED_CHAT_SOURCE_SCORE_DISPLAY", raising=False)
    items = [_news(1, "a.com", 0.9)]
    result = scores_for("x [N-001].", ["N-001"], {i.id: i for i in items})["N-001"]
    assert result["display"] == "colour" and result["colour"] == "green" and result["value"] == 0.69


def test_trusted_news_is_green_whatever_its_relevance(monkeypatch):
    monkeypatch.delenv("UNIFIED_CHAT_SOURCE_SCORE_DISPLAY", raising=False)
    items = [_news(1, "satp.org", 0.02, trusted=True), _news(2, "trusted.org", None, trusted=True)]
    assert _colours(items, "x [N-001][N-002].") == {"N-001": "green", "N-002": "green"}


def test_other_news_and_social_follow_their_own_relevance_threshold(monkeypatch):
    monkeypatch.delenv("UNIFIED_CHAT_SOURCE_SCORE_DISPLAY", raising=False)
    items = [_news(1, "a.com", 0.55), _news(2, "b.com", 0.45), _news(3, "c.com", None),
             _social(1, 0.12), _social(2, 0.08, author="b")]
    assert _colours(items, "x [N-001][N-002][N-003][S-001][S-002].") == {
        "N-001": "green", "N-002": "yellow", "N-003": None, "S-001": "green", "S-002": "yellow"}
    monkeypatch.setenv("UNIFIED_CHAT_RELEVANT_SOCIAL", "0.2")
    assert _colours(items, "x [S-001].")["S-001"] == "yellow"


def test_score_display_keeps_the_numeric_chip(monkeypatch):
    monkeypatch.setenv("UNIFIED_CHAT_SOURCE_SCORE_DISPLAY", "score")
    items = [_news(1, "satp.org", 0.02, trusted=True), _news(2, "t.org", None, trusted=True)]
    result = scores_for("x [N-001][N-002].", ["N-001", "N-002"], {i.id: i for i in items})
    assert result["N-001"]["display"] == "score" and "colour" not in result["N-001"] and result["N-002"] is None


def test_stored_scores_follow_the_current_display(monkeypatch):
    stored = {"value": 0.63, "band": "medium", "relevance": 0.8, "trusted": False, "outlets": 1}
    monkeypatch.delenv("UNIFIED_CHAT_SOURCE_SCORE_DISPLAY", raising=False)
    assert with_display(stored, "news")["colour"] == "green"
    assert with_display({**stored, "display": "colour", "colour": "green"}, "social", ) == {**stored, "display": "colour", "colour": "green"}
    monkeypatch.setenv("UNIFIED_CHAT_SOURCE_SCORE_DISPLAY", "score")
    assert with_display({**stored, "display": "colour", "colour": "green"}, "news") == {**stored, "display": "score"}
    assert with_display(None, "news") is None


# --- support display (default): colour by how well the source backs the sentences citing it ------------------

import asyncio  # noqa: E402

from unified_chat.source_score import citing_sentences, display_mode  # noqa: E402
from unified_chat.support import SupportGrades, apply_support  # noqa: E402


class _LLM:
    def __init__(self, grades=None, error=None):
        self.grades, self.error, self.prompts = grades, error, []

    async def complete_json(self, prompt, schema, **kwargs):
        self.prompts.append(prompt)
        if self.error:
            raise self.error
        return schema.model_validate({"grades": [{"id": k, "support": v} for k, v in self.grades.items()]})


def _cited(items, answer):
    by_id = {i.id: i for i in items}
    return [{"id": k, "source": by_id[k].source, "score": v} for k, v in scores_for(answer, list(by_id), by_id).items()], by_id


def test_support_is_the_default_display(monkeypatch):
    monkeypatch.delenv("UNIFIED_CHAT_SOURCE_SCORE_DISPLAY", raising=False)
    assert display_mode() == "support"
    monkeypatch.setenv("UNIFIED_CHAT_SOURCE_SCORE_DISPLAY", "nonsense")
    assert display_mode() == "support"


def test_citing_sentences_maps_each_source_to_its_sentences():
    answer = "Five died in Kech [N-001, S-001]. Officials confirmed it [N-001].\nPosts mocked it [S-001]."
    assert citing_sentences(answer) == {
        "N-001": ["Five died in Kech [N-001, S-001].", "Officials confirmed it [N-001]."],
        "S-001": ["Five died in Kech [N-001, S-001].", "Posts mocked it [S-001]."]}


def test_support_grades_set_the_colour_and_trusted_news_stays_green(monkeypatch):
    monkeypatch.delenv("UNIFIED_CHAT_SOURCE_SCORE_DISPLAY", raising=False)
    items = [_news(1, "satp.org", 0.95, trusted=True), _news(2, "a.com", 0.02), _social(1, 0.0001)]
    answer = "Attack in Kech [N-001]. Army denied it [N-002]. Posts claim more deaths [S-001]."
    citations, by_id = _cited(items, answer)
    llm = _LLM({"N-001": "unsupported", "N-002": "supported", "S-001": "supported"})
    out = {c["id"]: c["score"] for c in asyncio.run(apply_support(llm, answer, citations, by_id, budget=None))}
    assert out["N-001"]["colour"] == "green" and out["N-001"]["support"] == "unsupported"   # trusted: always green
    assert out["N-002"]["colour"] == "green"                                           # low relevance, but backs it
    assert out["S-001"]["colour"] == "green" and out["S-001"]["display"] == "support"
    assert "Attack in Kech [N-001]." in llm.prompts[0] and "untrusted" in llm.prompts[0]


def test_support_failure_keeps_the_relevance_colours(monkeypatch):
    monkeypatch.delenv("UNIFIED_CHAT_SOURCE_SCORE_DISPLAY", raising=False)
    items = [_news(1, "a.com", 0.9)]
    citations, by_id = _cited(items, "x [N-001].")
    out = asyncio.run(apply_support(_LLM(error=TimeoutError()), "x [N-001].", citations, by_id, budget=None))
    assert out == citations and out[0]["score"]["display"] == "colour"


def test_no_grading_call_outside_support_mode(monkeypatch):
    monkeypatch.setenv("UNIFIED_CHAT_SOURCE_SCORE_DISPLAY", "colour")
    items = [_news(1, "a.com", 0.9)]
    citations, by_id = _cited(items, "x [N-001].")
    llm = _LLM({"N-001": "supported"})
    assert asyncio.run(apply_support(llm, "x [N-001].", citations, by_id, budget=None)) == citations
    assert llm.prompts == []


def test_stored_support_grades_follow_the_display_setting(monkeypatch):
    stored = {"value": 0.63, "band": "medium", "relevance": 0.8, "trusted": False, "outlets": 1,
              "support": "partial", "display": "support", "colour": "yellow"}
    monkeypatch.delenv("UNIFIED_CHAT_SOURCE_SCORE_DISPLAY", raising=False)
    assert with_display(stored, "news")["colour"] == "yellow"                          # support kept on history
    monkeypatch.setenv("UNIFIED_CHAT_SOURCE_SCORE_DISPLAY", "colour")
    shown = with_display(stored, "news")
    assert shown["display"] == "colour" and shown["colour"] == "green" and "support" not in shown


def test_grade_schema_rejects_unknown_labels():
    import pydantic
    with pytest.raises(pydantic.ValidationError):
        SupportGrades.model_validate({"grades": [{"id": "N-001", "support": "maybe"}]})


def test_stored_support_of_trusted_news_is_green(monkeypatch):
    monkeypatch.delenv("UNIFIED_CHAT_SOURCE_SCORE_DISPLAY", raising=False)
    stored = {"value": 0.8, "band": "high", "relevance": 0.9, "trusted": True, "outlets": 1,
              "support": "unsupported", "display": "support", "colour": "yellow"}
    assert with_display(stored, "news")["colour"] == "green"
    assert with_display({**stored, "trusted": False}, "news")["colour"] == "yellow"
