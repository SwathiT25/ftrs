"""Keyword filter (parse / OpenSearch query / which stories are about it) and the Gemma summary service (load control, cache, fallback)."""
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib import news_keyword as KW  # noqa: E402
from lib import news_summary as SM  # noqa: E402


def test_word_forms_and_related():
    f = KW.word_forms("flood")
    assert {"flood", "floods", "flooding", "flooded"} <= set(f)
    assert {"run", "running", "runs"} <= set(KW.word_forms("run"))
    assert {"protest", "protests", "protesting", "protested"} <= set(KW.word_forms("protests"))
    assert "policies" in KW.word_forms("policy")
    assert KW.word_forms("洪水") == ["洪水"]                       # other scripts are matched as typed
    q = KW.parse("flood")
    forms = q.alternatives[0]["must"][0].forms
    assert "inundation" in forms and "flash flood" in forms and "flooding" in forms
    assert "inundation" not in KW.parse("flood", related=False).alternatives[0]["must"][0].forms


def test_parse_operators():
    q = KW.parse('flood relief "flash flood" -dam')
    a = q.alternatives[0]
    assert [i.text for i in a["must"]] == ["flood", "relief", "flash flood"] and a["must"][2].phrase
    assert [i.text for i in a["not"]] == ["dam"]
    q = KW.parse("flood OR landslide")
    assert len(q.alternatives) == 2
    for bad in ("", "   ", "-dam"):
        with pytest.raises(KW.KeywordError):
            KW.parse(bad)
    with pytest.raises(KW.KeywordError):
        KW.parse("x" * 200)
    with pytest.raises(KW.KeywordError):
        KW.parse(" ".join(f"w{i}" for i in range(12)))


def test_query_is_a_pure_read_filter_on_title_and_summary():
    q = KW.parse('flood -dam')
    body = KW.os_query(q, pd.Timestamp("2026-11-01", tz="UTC"), pd.Timestamp("2026-11-02", tz="UTC"))
    txt = str(body)
    assert "title^3" in txt and "summary^2" in txt and "content" not in txt          # title / summary only
    assert "published_at" in txt and "must_not" in txt


def test_reader_is_read_only():
    r = KW.OSReader(url="https://x", user="u", password="p")
    with pytest.raises(PermissionError):
        r._post("/full-articles/_doc/1", {})
    with pytest.raises(PermissionError):
        r._post("/_bulk", {})


def _mem():
    rows = []
    def add(story, n, matched_ids, base):
        for i in range(n):
            rows.append({"story_id": story, "source_table": "scraped_articles", "article_id": base + i, "ts": 1000.0 + i})
    add("A", 10, None, 100)         # flood story: 8 of 10 match
    add("B", 20, None, 200)         # war story that mentions flood once: 1 of 20
    add("C", 3, None, 300)          # 2 of 3
    return pd.DataFrame(rows)


def test_a_story_must_really_be_about_the_keyword():
    keys = [("scraped_articles", str(100 + i)) for i in range(8)] + [("scraped_articles", "200")] + [("scraped_articles", "300"), ("scraped_articles", "301")]
    g = KW.story_matches(_mem(), keys, 0, 5000, 0.30, 2)
    assert bool(g.loc["A", "qualifies"]) and g.loc["A", "n_match"] == 8
    assert not bool(g.loc["B", "qualifies"])                  # one passing mention
    assert bool(g.loc["C", "qualifies"])
    # articles outside the period do not count
    g2 = KW.story_matches(_mem(), keys, 1000.5, 5000, 0.30, 2)
    assert g2.loc["A", "n_period"] == 9
    assert len(KW.story_matches(_mem(), [], 0, 5000, 0.3, 2)) == 0


# ---------------------------------------------------------------------------------------------------------------------------------
class FakeGemma(SM.GemmaClient):
    def __init__(self, delay=0.0, fail=False):
        super().__init__("http://fake/v1", "fake")
        self.delay, self.fail, self.inflight, self.peak, self.n = delay, fail, 0, 0, 0
        self.l = threading.Lock()

    def complete(self, system, user):
        with self.l:
            self.inflight += 1; self.peak = max(self.peak, self.inflight); self.n += 1
        try:
            time.sleep(self.delay)
            if self.fail:
                raise RuntimeError("down")
            assert "ONLY facts" in system and "[1]" in user
            return "Heavy rain flooded parts of the state, and relief camps were opened for thousands of people."
        finally:
            with self.l:
                self.inflight -= 1


def texts(pairs):
    return {(a, str(b)): {"title": f"T{b}", "summary": f"Summary of article {b}. More detail here."} for a, b in pairs}


def svc(tmp_path, client, **kw):
    return SM.SummaryService(client, texts, tmp_path / "c.json", **kw)


def test_summary_is_made_once_cached_and_persisted(tmp_path):
    g = FakeGemma()
    s = svc(tmp_path, g)
    pairs = [("t", 1), ("t", 2)]
    t, pending = s.get("ch_1", 10, pairs)
    assert t is None and pending                              # the request never waits for the model
    assert s.drain(5)
    t, pending = s.get("ch_1", 10, pairs)
    assert t.startswith("Heavy rain") and not pending and g.n == 1
    assert svc(tmp_path, FakeGemma()).get("ch_1", 10, pairs)[0] == t       # survives a restart
    s.get("ch_1", 12, pairs); s.drain(5)
    assert g.n == 1                                           # small growth: not asked again
    s.cache["ch_1"]["at"] -= 7200
    s.get("ch_1", 30, pairs); s.drain(5)
    assert g.n == 2                                           # grew a lot and is older than an hour: regenerated


def test_model_load_is_capped(tmp_path):
    g = FakeGemma(delay=0.15)
    s = svc(tmp_path, g, max_concurrency=2, queue_max=5)
    for i in range(12):
        s.get(f"ch_{i}", 5, [("t", i)])
    assert s.drain(10)
    assert g.peak <= 2                                        # never more than 2 calls in flight
    assert s.stats["skipped_busy"] >= 5                       # the queue is bounded: the rest are simply asked for later
    assert g.n <= 8


def test_per_minute_budget(tmp_path):
    t = [1000.0]
    g = FakeGemma()
    s = svc(tmp_path, g, max_per_min=2, clock=lambda: t[0])
    for i in range(2):
        s.get(f"k{i}", 5, [("t", i)])
    assert s.drain(5) and g.n == 2
    assert len(s.calls) == 2


def test_circuit_breaker_and_fallback(tmp_path):
    t = [1000.0]
    g = FakeGemma(fail=True)
    s = svc(tmp_path, g, breaker_fails=2, breaker_cooldown=100, clock=lambda: t[0])
    for i in range(2):
        s.get(f"k{i}", 5, [("t", i)]); s.drain(5)
    assert s.status()["breaker_open"]
    n = g.n
    assert s.get("k9", 5, [("t", 9)]) == (None, False)        # breaker open: the model is left alone, the caller uses its fallback
    assert g.n == n
    t[0] += 101
    g.fail = False
    s.get("k9", 5, [("t", 9)]); s.drain(5)
    assert s.get("k9", 5, [("t", 9)])[0]


def test_disabled_or_unconfigured_never_calls():
    s = SM.SummaryService(SM.GemmaClient("", ""), texts, None)
    assert s.get("k", 1, [("t", 1)]) == (None, False)


def test_clean_and_extract():
    assert SM.clean("Here is the brief:\n**Floods** hit the coast. Thousands were moved to relief camps today.") == "Floods hit the coast. Thousands were moved to relief camps today."
    assert SM.clean("ok") is None
    assert len(SM.extract("A. " * 200)) <= 330


def test_snippet_uses_the_body_opening_cut_at_a_sentence():
    body = "First sentence here. " * 100
    s = KW.snippet(body, 900)
    assert len(s) <= 900 and s.endswith(".")
    assert KW.snippet("  short   text ") == "short text" and KW.snippet(None) == ""
