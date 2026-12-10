"""BERT Semantic Hierarchy v4 taxonomy: parsing, cascade selection, BM25 + dense search specs."""

import os
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from summarizer_backend.services import taxonomy_v4 as t  # noqa: E402
from summarizer_backend.services import summarizer_service as svc  # noqa: E402
from summarizer_backend.schemas.alert_sessions import AlertSessionIn  # noqa: E402
from summarizer_backend.schemas.digest import DigestSettingsIn  # noqa: E402


def _counts(tree):
    topics = [x for d in tree["domains"] for x in d["topics"]]
    cats = [x for tp in topics for x in tp["categories"]]
    subs = [x for c in cats for x in c["subtopics"]]
    return len(tree["domains"]), len(topics), len(cats), len(subs)


def test_parses_the_full_part1_hierarchy_and_ignores_part2():
    # 10 / 38 / 105 / 297 in the file, minus D00 "Non-relevant / Other" (1 / 2 / 4).
    assert _counts(t.get_tree()) == (9, 37, 103, 293)
    assert t.unknown_codes(["D00", "D00.T01.C01.S01"]) == ["D00", "D00.T01.C01.S01"]
    names = [s["name"] for d in t.get_tree()["domains"] for tp in d["topics"]
             for c in tp["categories"] for s in c["subtopics"]]
    assert not any("[" in n for n in names)  # "[catch-all]" etc. stripped
    assert t.unknown_codes(["SA.01", "AE01"]) == ["SA.01", "AE01"]  # Part 2 not loaded


def test_every_subtopic_has_curated_keywords():
    subs = t.expand([d["code"] for d in t.get_tree()["domains"]])
    assert len(subs) == 293 and all(4 <= len(s["keywords"]) <= 8 for s in subs)


@pytest.mark.parametrize("code, n", [
    ("D01", 62), ("D01.T01", None), ("D01.T01.C01", 6), ("D01.T01.C01.S02", 1),
])
def test_selecting_any_level_selects_all_subtopics_beneath(code, n):
    subs = t.expand([code])
    assert all(s["code"].startswith(code) for s in subs)
    if n is not None:
        assert len(subs) == n


def test_overlapping_selection_is_deduplicated():
    assert len(t.expand(["D01", "D01.T01", "D01.T01.C01.S02"])) == 62


def test_search_specs_bm25_keywords_and_dense_sentence():
    specs, truncated = t.search_specs(["D01.T01.C01.S02"])
    assert not truncated
    spec = specs[0]
    assert spec["dense"] == "Threaten boycott, embargo, sanctions or punitive tariffs"
    assert "trade embargo" in spec["bm25"]
    assert spec["path"].startswith("Conflict, Coercion & Security › ")


def test_search_specs_cap():
    specs, truncated = t.search_specs(["D01"], max_leaves=10)
    assert len(specs) == 10 and truncated


def test_schemas_validate_codes_and_allow_taxonomy_only():
    AlertSessionIn(name="n", interval_hours=24, recipients=["sharanraj3012@gmail.com"],
                   taxonomy_codes=["D01.T01.C01"])
    with pytest.raises(ValidationError):
        AlertSessionIn(name="n", interval_hours=24, recipients=["sharanraj3012@gmail.com"],
                       taxonomy_codes=["D99"])
    DigestSettingsIn(to_emails=["sharanraj3012@gmail.com"], send_time="07:00", taxonomy_codes=["D04"])
    with pytest.raises(ValidationError):
        DigestSettingsIn(to_emails=["sharanraj3012@gmail.com"], send_time="07:00")  # neither


def test_search_runs_bm25_on_keywords_and_dense_on_sentence(monkeypatch):
    bm25_queries, dense_queries, rerank_queries = [], [], []

    class _Backend:
        def bm25_search(self, text, filters, size, prefilter_article_ids=None):
            bm25_queries.append(text)
            return []

        def vector_search(self, vector, filters, size, prefilter_article_ids=None):
            return []

    monkeypatch.setattr(svc, "_get_backend", lambda: _Backend())
    monkeypatch.setattr(svc, "_vector_search_enabled", lambda: True)
    monkeypatch.setattr(svc, "_embed_keyword", lambda text: dense_queries.append(text) or [0.1])
    monkeypatch.setattr(svc, "_date_scoped_article_ids", lambda a, b, window=None: None)
    specs, _ = t.search_specs(["D01.T01.C01.S02"])
    svc.search_and_summarize("", "2026-10-08", "2026-10-08", taxonomy_queries=specs)
    assert bm25_queries == [" ".join(specs[0]["bm25"])]
    assert dense_queries == [specs[0]["dense"]]


def test_digest_scheduled_window_ends_at_send_time(monkeypatch):
    from summarizer_backend.services import scheduler as sch
    captured = {}
    monkeypatch.setattr(sch.digest_store, "load_settings", lambda uid: {
        "user_id": 43, "keyword": "x", "send_time": "12:02", "timezone": "Asia/Kolkata", "enabled": True,
        "to_emails": ["sharanraj3012@gmail.com"]})
    monkeypatch.setattr(sch.digest_store, "already_ran", lambda uid, since: False)
    monkeypatch.setattr(sch.digest_store, "today_attempts", lambda uid, since: (False, 0, None))
    monkeypatch.setattr(sch.digest_store, "append_history", lambda uid, e: e)
    monkeypatch.setattr(sch, "search_and_summarize", lambda *a, **k: captured.update(k) or
                        {"count": 0, "events": [], "summary": "", "all_sources": []})
    ist = ZoneInfo("Asia/Kolkata")

    class _Late(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 10, 8, 12, 13, tzinfo=ist).astimezone(tz)

    monkeypatch.setattr(sch, "datetime", _Late)
    sch._run_digest_job_locked(43)
    start, end = captured["time_window"]
    assert end == datetime(2026, 10, 8, 12, 2, tzinfo=ist) and end - start == timedelta(hours=24)


def test_large_date_scope_is_searched_in_chunks_not_dropped(monkeypatch):
    """Two IST days exceed one terms filter (~62k ids > 60k): the ids must be searched in chunks,
    never replaced by an unfiltered search (which returned old articles and 0-2 results)."""
    seen_chunks = []

    class _Backend:
        def bm25_search(self, text, filters, size, prefilter_article_ids=None):
            seen_chunks.append(None if prefilter_article_ids is None else len(prefilter_article_ids))
            return []

        def vector_search(self, *a, **k):
            return []

    ids = list(range(svc._DATE_PREFILTER_MAX_IDS + 2640))
    monkeypatch.setattr(svc, "_get_backend", lambda: _Backend())
    monkeypatch.setattr(svc, "_vector_search_enabled", lambda: False)
    monkeypatch.setattr(svc, "_date_scoped_article_ids", lambda a, b, window=None: ids)
    svc.search_and_summarize("x", "2026-10-07", "2026-10-08")
    assert seen_chunks == [svc._DATE_PREFILTER_MAX_IDS, 2640]


# --- country focus ------------------------------------------------------------------------------

def _capture_search(monkeypatch):
    bm25, dense, rerank = [], [], {}

    class _Backend:
        def bm25_search(self, text, filters, size, prefilter_article_ids=None):
            bm25.append(text)
            return []

        def vector_search(self, *a, **k):
            return []

    monkeypatch.setattr(svc, "_get_backend", lambda: _Backend())
    monkeypatch.setattr(svc, "_vector_search_enabled", lambda: True)
    monkeypatch.setattr(svc, "_embed_keyword", lambda text: dense.append(text) or [0.1])
    monkeypatch.setattr(svc, "_date_scoped_article_ids", lambda a, b, window=None: None)
    return bm25, dense


def test_countries_are_folded_into_one_query_per_topic(monkeypatch):
    bm25, dense = _capture_search(monkeypatch)
    specs, _ = t.search_specs(["D01.T01.C01.S02"])
    svc.search_and_summarize("protest", "2026-10-08", "2026-10-08", taxonomy_queries=specs,
                             focus_countries=["Pakistan", "China", "India"])
    # one search per query, not one per query x country
    assert sorted(bm25) == sorted(["protest Pakistan China India",
                                   " ".join(specs[0]["bm25"]) + " Pakistan China India"])
    assert sorted(dense) == sorted(["protest in Pakistan, China or India",
                                    f"{specs[0]['dense']} in Pakistan, China or India"])


def test_no_country_means_no_country_focus(monkeypatch):
    bm25, dense = _capture_search(monkeypatch)
    specs, _ = t.search_specs(["D01.T01.C01.S02"])
    svc.search_and_summarize("", "2026-10-08", "2026-10-08", taxonomy_queries=specs, focus_countries=[])
    assert bm25 == [" ".join(specs[0]["bm25"])] and dense == [specs[0]["dense"]]


def test_llm_verify_keeps_only_confirmed_articles(monkeypatch):
    hits = [svc.SearchHit(doc_id=f"d{i}", article_id=i, sourceurl=f"u{i}", content_hash="h",
                          source_domain="x", heading=h, chunk_text="", score=1.0, source={})
            for i, h in enumerate(["Army chief replaced in Pakistan", "IndiGo flight hit by lightning",
                                   "Pakistan test-fires missile"], start=1)]
    prompts = []

    class _LLM:
        def generate(self, messages):
            prompts.append(messages)
            return type("R", (), {"content": '{"relevant": [1, 3]}'})()

    monkeypatch.setattr(svc, "make_llm_client", lambda **k: _LLM())
    keep = svc._llm_verify(hits, ["Appoint, replace or retire senior military leadership"], ["Pakistan"])
    assert keep == {"d1", "d3"}
    assert "Pakistan" in prompts[0][0]["content"] and "Countries: Pakistan" in prompts[0][1]["content"]


def test_llm_verify_fails_open(monkeypatch):
    hits = [svc.SearchHit(doc_id="d1", article_id=1, sourceurl="u", content_hash="h", source_domain="x",
                          heading="h", chunk_text="", score=1.0, source={})]

    class _Down:
        def generate(self, messages):
            raise RuntimeError("llm down")

    monkeypatch.setattr(svc, "make_llm_client", lambda **k: _Down())
    assert svc._llm_verify(hits, ["x"], []) is None


def test_country_options_are_cleaned(monkeypatch):
    from summarizer_backend.services import gdelt_filters as g
    monkeypatch.setattr(g, "get_countries", lambda: [
        {"code": "OC", "name": ","}, {"code": "RB", "name": "Serbia (general),"},
        {"code": "YI", "name": "YI"}, {"code": "PK", "name": "Pakistan"}])
    assert g.get_country_options() == [{"code": "RB", "name": "Serbia"}, {"code": "PK", "name": "Pakistan"}]
    assert g.country_names(["PK", "XX"]) == ["Pakistan"] and g.country_names([]) == []
    assert g.unknown_country_codes(["PK", "XX"]) == ["XX"]


def test_country_guard_keeps_only_articles_about_the_country():
    def hit(i, heading, text="", action=None):
        return svc.SearchHit(doc_id=f"d{i}", article_id=i, sourceurl=f"u{i}", content_hash="h",
                             source_domain="x", heading=heading, chunk_text=text, score=1.0,
                             source={"gdelt": {"action_country": action}} if action else {})
    assert svc._about_countries(hit(1, "In Islamabad, Pakistan army chief meets envoy"), ["Pakistan"], ["PK"])
    assert svc._about_countries(hit(2, "Talks held", action="PK"), ["Pakistan"], ["PK"])       # GDELT location
    assert not svc._about_countries(hit(3, "Trump announces defense shipyard"), ["Pakistan"], ["PK"])
    assert not svc._about_countries(hit(4, "Pakistani-born author wins prize"), ["Pakistan"], [])  # whole word only
