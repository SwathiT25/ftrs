"""Social Summarizer hybrid retrieval (services/retrieval.py) and report generation, offline."""

from __future__ import annotations

import asyncio
from datetime import datetime

import pytest

from social_summarizer_backend.services import retrieval as R
from social_summarizer_backend.services import summarizer_service as S


def _post(platform, pk, content, day="2026-10-20", author="a", url=None, translation=""):
    return {"platform": platform, "pk": str(pk), "author": author, "content": content, "translation": translation,
            "date": datetime.fromisoformat(f"{day}T10:00:00"), "url": url}


# --- handles and terms ----------------------------------------------------------------------------

@pytest.mark.parametrize("raw, clean", [
    ("@usman_ali", "usman_ali"), ("u/uttam", "uttam"), ("U/Uttam", "uttam"), ("@ukraine_gov", "ukraine_gov"),
    ("dawn_com", "dawn_com"), ("  @Dawn_Com ", "dawn_com"),
])
def test_strip_handle_removes_a_prefix_not_characters(raw, clean):
    assert S._strip_handle(raw) == clean


def test_split_terms_moves_handles_out_of_the_keyword():
    phrases, handles = S.split_terms("BLA, @usman_ali, Balochistan, BLA", ["u/uttam"])
    assert phrases == ["BLA", "Balochistan"]
    assert handles == {"usman_ali", "uttam"}


# --- SQL lane -------------------------------------------------------------------------------------

def test_reddit_text_is_title_and_body():
    q, _ = S.build_lane_query("reddit", ["bla"], set(), "2026-10-01", "2026-10-02", cap=10, per_author=2, per_day=5)
    assert "COALESCE(title, '')" in q and "COALESCE(body, '')" in q


def test_keyword_lane_matches_text_translation_and_keyword_column():
    q, params = S.build_lane_query("twitter", ["Baloch Liberation Army"], set(), "2026-10-01", "2026-10-02",
                                   cap=300, per_author=10, per_day=40)
    assert "translated_text" in q and "keyword" in q
    assert len([p for p in params if str(p).startswith("\\y")]) == 3          # one regex per word
    assert "rn_author <= 10" in q and "rn_day <= 40" in q and "LIMIT 300" in q


def test_handles_lane_filters_on_the_account_not_the_keyword():
    q, params = S.build_lane_query("twitter", [], {"usman_ali"}, "2026-10-01", "2026-10-02",
                                   cap=300, per_author=300, per_day=40)
    assert "author_username" in q and "usman_ali" in params and "usmanali" in params
    assert not any(str(p).startswith("\\y") for p in params)


def test_every_platform_has_a_lane_and_pk_query():
    for channel in S.SUPPORTED_PLATFORMS:
        assert S.build_lane_query(channel, ["x"], set(), "", "", cap=1, per_author=1, per_day=1)[0]
        assert "= ANY(%s)" in S.build_pk_query(channel)


# --- de-duplication and selection -----------------------------------------------------------------

def test_dedupe_folds_retweets_and_shared_links():
    text = "Pakistan Army convoy attacked near Turbat, six soldiers killed according to officials"
    posts = [_post("twitter", 1, text), _post("twitter", 2, "RT @someone: " + text + " https://t.co/x"),
             _post("reddit", 3, "different post entirely about something else here", url="https://x.example/a"),
             _post("telegram", 4, "yet another unrelated message with its own words", url="https://x.example/a")]
    kept = R._dedupe(posts)
    assert [p["pk"] for p in kept] == ["1", "3"]
    assert kept[0]["duplicates"] == 1 and kept[1]["duplicates"] == 1


def test_select_round_robins_platforms_and_caps_authors():
    posts = ([_post("twitter", i, f"t{i}", author="same", day=f"2026-10-{i + 1:02d}") for i in range(10)]
             + [_post("reddit", 100 + i, f"r{i}", author=f"r{i}", day=f"2026-10-{i + 11:02d}") for i in range(2)])
    chosen = R._select(posts, total=4, days=30)
    platforms = [p["platform"] for p in chosen]
    assert platforms.count("reddit") == 2 and platforms.count("twitter") == 2      # round robin, best first
    chosen = R._select(posts, total=6, days=30)
    assert [p["platform"] for p in chosen].count("reddit") == 2 and len(chosen) == 6  # spare slots filled
    assert len(R._select(posts, total=50, days=30)) == len(posts)


# --- retrieve() with the lanes stubbed ------------------------------------------------------------

@pytest.fixture
def lanes(monkeypatch):
    state = {"sql": {}, "index": [], "judge": None, "score": True, "sql_error": None}

    def sql_lane(channel, phrases, handles, start, end, per_day):
        if state["sql_error"]:
            raise state["sql_error"]
        return [dict(p) for p in state["sql"].get(channel, [])]

    def index_lane(topics, channels, start, end):
        return [dict(p, rrf=0.02, topics={0}, lanes={"index_vector"}) for p in state["index"]], {"index_candidates": len(state["index"])}

    def score(topics, posts):
        for p in posts:
            p["relevance"] = 0.6 if "relevant" in p["content"] else 0.4
        return state["score"]

    def judge(topics, posts):
        if state["judge"] is None:
            return [None] * len(posts)
        return [state["judge"](p) for p in posts]

    monkeypatch.setattr(R, "_sql_lane", sql_lane)
    monkeypatch.setattr(R, "_index_lane", index_lane)
    monkeypatch.setattr(R, "_score", score)
    monkeypatch.setattr(R, "_judge", judge)
    monkeypatch.setattr(R, "expand_topics", lambda kws: [R.Topic(k) for k in kws])
    return state


def test_literal_and_index_hits_merge_and_the_judge_decides(lanes):
    lanes["sql"] = {"twitter": [_post("twitter", 1, "BLA attack relevant"), _post("twitter", 2, "bla bla bla nothing", author="b")]}
    lanes["index"] = [_post("reddit", 9, "Baloch Liberation Army relevant claim", author="c"), _post("twitter", 1, "BLA attack relevant")]
    lanes["judge"] = lambda p: "relevant" in p["content"]
    posts, m = R.retrieve("BLA", "2026-10-01", "2026-10-28", [], ["twitter", "reddit"], 10)
    assert sorted(p["pk"] for p in posts) == ["1", "9"]
    merged = next(p for p in posts if p["pk"] == "1")
    assert merged["lanes"] == ["index_vector", "postgres"] and merged["literal"] is True
    assert m["judge_rejected"] == 1


def test_without_a_judge_literal_matches_stay_and_weak_semantic_hits_go(lanes):
    lanes["sql"] = {"twitter": [_post("twitter", 1, "BLA claims attack")]}
    lanes["index"] = [_post("reddit", 9, "unrelated semantic neighbour", author="c")]
    posts, _ = R.retrieve("BLA", "2026-10-01", "2026-10-28", [], ["twitter", "reddit"], 10)
    assert [p["pk"] for p in posts] == ["1"]


def test_out_of_window_and_empty_posts_are_dropped(lanes):
    lanes["sql"] = {"twitter": [_post("twitter", 1, "BLA relevant", day="2026-09-01"), _post("twitter", 2, "  "),
                                _post("twitter", 3, "BLA relevant ok", day="2026-10-10", author="z")]}
    posts, _ = R.retrieve("BLA", "2026-10-01", "2026-10-28", [], ["twitter"], 10)
    assert [p["pk"] for p in posts] == ["3"]


def test_handles_skip_the_index_and_the_author_cap(lanes, monkeypatch):
    called = []
    monkeypatch.setattr(R, "_index_lane", lambda *a: called.append(1) or ([], {}))
    lanes["sql"] = {"twitter": [_post("twitter", i, f"post {i}", author="usman_ali") for i in range(8)]}
    posts, _ = R.retrieve("", "2026-10-01", "2026-10-28", ["@usman_ali"], ["twitter"], 6)
    assert not called and len(posts) == 6


def test_all_lanes_failing_raises_instead_of_reporting_no_posts(lanes, monkeypatch):
    lanes["sql_error"] = RuntimeError("db down")
    monkeypatch.setattr(R, "_index_lane", lambda *a: (_ for _ in ()).throw(RuntimeError("index down")))
    with pytest.raises(R.RetrievalUnavailable):
        R.retrieve("BLA", "2026-10-01", "2026-10-28", [], ["twitter"], 10)


def test_one_failed_platform_is_reported_not_fatal(lanes, monkeypatch):
    real = R._sql_lane

    def flaky(channel, *a):
        if channel == "reddit":
            raise RuntimeError("timeout")
        return real(channel, *a)

    monkeypatch.setattr(R, "_sql_lane", flaky)
    lanes["sql"] = {"twitter": [_post("twitter", 1, "BLA relevant")]}
    posts, m = R.retrieve("BLA", "2026-10-01", "2026-10-28", [], ["twitter", "reddit"], 10)
    assert m["postgres_failed"] == ["reddit"] and [p["pk"] for p in posts] == ["1"]


# --- summary --------------------------------------------------------------------------------------

def test_summary_failure_raises_instead_of_returning_the_error_text(monkeypatch):
    monkeypatch.setattr(S, "_llm", lambda: (object(), "m"))
    monkeypatch.setattr(S, "_complete", lambda *a, **k: (_ for _ in ()).throw(TimeoutError("slow")))
    with pytest.raises(S.SummaryError):
        S._generate_llm_summary("BLA", [_post("twitter", 1, "x")])


def test_every_post_reaches_the_llm_through_chunk_notes(monkeypatch):
    calls = []

    def complete(client, model, system, prompt, max_tokens):
        calls.append(prompt)
        return "notes [#1]" if "Posts:" in prompt else "SITUATION REPORT"

    monkeypatch.setattr(S, "_llm", lambda: (object(), "m"))
    monkeypatch.setattr(S, "_complete", complete)
    n = S.LLM_CHUNK * 2 + 5
    out = S._generate_llm_summary("BLA", [_post("twitter", i, f"post {i}") for i in range(n)])
    notes = [c for c in calls if "Posts:" in c]
    assert out == "SITUATION REPORT" and len(notes) == 3
    assert f"[#{n}]" in notes[-1] and "Analyst Notes:" in calls[-1]


def test_router_maps_failures_without_leaking_exception_text(monkeypatch):
    from fastapi import HTTPException
    from social_summarizer_backend.routers import summarizer as router
    from social_summarizer_backend.schemas.summarizer import GenerateReportRequest

    req = GenerateReportRequest(keyword="BLA", start_date="2026-10-01", end_date="2026-10-02")
    for exc, status in [(R.RetrievalUnavailable("pg at 10.0.0.1 refused"), 503),
                        (S.SummaryError("llm"), 502), (ValueError("secret internals"), 500)]:
        monkeypatch.setattr(router, "search_and_summarize", lambda *a, _e=exc, **k: (_ for _ in ()).throw(_e))
        with pytest.raises(HTTPException) as info:
            asyncio.run(router.generate_report(req, {"id": 1}))
        assert info.value.status_code == status
        assert "10.0.0.1" not in str(info.value.detail) and "secret" not in str(info.value.detail)
