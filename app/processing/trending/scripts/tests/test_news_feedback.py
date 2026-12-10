"""Thumbs up / down (+ reasons) on the bell's stories: validation, the story snapshot, one vote per user/story/day, and that nothing else is written."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "UI"))
pytest.importorskip("pycountry")
import news_api as NA  # noqa: E402
from lib import news_feedback as FB  # noqa: E402
from test_news_bell_api import api  # noqa: E402,F401
from test_news_single_clustering import st  # noqa: E402,F401

SCOPE = {"country": "IN", "keyword": "flood", "window": "7d"}


def rows(a, sql="SELECT * FROM bell_feedback ORDER BY updated_at"):
    with a.store() as s:
        return s.df(sql)


def vote(a, sid, v, reasons=None, user="u1", **kw):
    return a.feedback({"user": user, "story_id": sid, "vote": v, "reasons": reasons or [], **SCOPE, **kw})


def test_thumbs_up_keeps_a_snapshot_of_the_story_as_shown(api):
    a, c, _ = api
    assert vote(a, c["chain_id"], 1)["ok"]
    r = rows(a).iloc[0]
    assert r["vote"] == 1 and r["user_key"] == "u1" and r["story_id"] == c["chain_id"]
    assert r["snap"] == "server" and r["rank"] == 1 and r["country"] == "IN" and r["keyword"] == "flood"
    assert r["title"] and r["n_articles"] >= 1 and r["n_publishers"] >= 1 and r["sources"].startswith(("", " ")) and "http" in r["sources"]
    assert r["reasons"] is None or r["reasons"] != r["reasons"]       # NULL / NaN: reasons belong to a thumbs down only


def test_thumbs_down_with_reasons_replaces_the_vote_of_the_same_day(api):
    a, c, _ = api
    vote(a, c["chain_id"], 1)
    vote(a, c["chain_id"], -1, ["wrong_country", "duplicate"])
    vote(a, c["chain_id"], -1, ["duplicate", "wrong_country", "duplicate"])            # order and repeats do not matter
    r = rows(a)
    assert len(r) == 1 and r.iloc[0]["vote"] == -1 and r.iloc[0]["reasons"] == "wrong_country|duplicate"
    assert a.feedback_votes("u1", [c["chain_id"]])["votes"] == {c["chain_id"]: {"vote": -1, "reasons": ["wrong_country", "duplicate"], "comment": ""}}
    assert a.feedback_votes("someone-else", [c["chain_id"]])["votes"] == {}


def test_taking_the_vote_back_removes_it_and_reasons_are_only_kept_for_a_thumbs_down(api):
    a, c, _ = api
    vote(a, c["chain_id"], 1, ["duplicate"])
    assert rows(a).iloc[0]["reasons"] is None or rows(a).iloc[0]["reasons"] != rows(a).iloc[0]["reasons"]
    vote(a, c["chain_id"], 0)
    assert len(rows(a)) == 0 and a.feedback_votes("u1", [c["chain_id"]])["votes"] == {}


def test_different_readers_vote_separately(api):
    a, c, _ = api
    vote(a, c["chain_id"], 1, user="u1"); vote(a, c["chain_id"], -1, ["not_important"], user="u2")
    assert sorted(rows(a)["vote"]) == [-1, 1]


def test_story_that_left_the_list_is_kept_with_the_title_the_browser_knew(api):
    a, *_ = api
    vote(a, "no_such_story", -1, ["not_trending"], title="Old headline")
    r = rows(a).iloc[0]
    assert r["snap"] == "client" and r["title"] == "Old headline" and not (r["rank"] == r["rank"] and r["rank"] is not None)


@pytest.mark.parametrize("body", [
    {"user": "bad user!", "story_id": "x", "vote": 1}, {"user": "u", "story_id": "x y", "vote": 1}, {"user": "u", "story_id": "x", "vote": 2},
    {"user": "u", "story_id": "x", "vote": True}, {"user": "u", "story_id": "x", "vote": -1, "reasons": ["made_up"]},
    {"user": "u", "story_id": "x", "vote": -1, "reasons": "duplicate"}, {"user": "u", "story_id": "x", "vote": 1, "keyword": "k" * 300},
    {"user": None, "story_id": "x", "vote": 1}])
def test_bad_input_is_refused_and_nothing_is_written(api, body):
    a, *_ = api
    with pytest.raises(NA.ApiError):
        a.feedback(body)
    with a.store() as s:
        assert not s.scalar("SELECT to_regclass('bell_feedback') IS NOT NULL") or s.scalar("SELECT count(*) FROM bell_feedback") == 0


def test_a_reader_cannot_flood_the_table(api):
    a, c, _ = api
    FB._HITS.clear()
    for i in range(FB.RATE_PER_MIN):
        assert FB.check_rate("flooder")
    assert not FB.check_rate("flooder") and FB.check_rate("calm")
    with pytest.raises(NA.ApiError) as e:
        for _ in range(FB.RATE_PER_MIN + 1):
            vote(a, c["chain_id"], 1, user="flooder2")
    assert getattr(e.value, "status", 429) == 429
    FB._HITS.clear()


def test_votes_route_and_post_route(api):
    a, c, _ = api
    out = NA.route_post(a, "/api/news/bell_feedback", {"user": "u9", "story_id": c["chain_id"], "vote": 1, **SCOPE})
    assert out["ok"]
    got = NA.route_get(a, "/api/news/bell_votes", {"user": ["u9"], "ids": [c["chain_id"] + ",zzz"]})
    assert got["votes"][c["chain_id"]]["vote"] == 1
    assert "articles" in a.bell("IN", None, "flood", "7d", 10, summaries=False)["items"][0]


def test_thumbs_down_keeps_a_free_text_comment_and_cleans_it(api):
    a, c, _ = api
    vote(a, c["chain_id"], -1, ["other"], comment="  The story\n is   about\x00 a different dam  ")
    r = rows(a).iloc[0]
    assert r["comment"] == "The story is about a different dam" and r["reasons"] == "other"
    assert a.feedback_votes("u1", [c["chain_id"]])["votes"][c["chain_id"]]["comment"] == "The story is about a different dam"
    vote(a, c["chain_id"], -1, ["other"], comment="Second version")                     # replaces it
    assert len(rows(a)) == 1 and rows(a).iloc[0]["comment"] == "Second version"
    vote(a, c["chain_id"], 1, comment="not kept with a thumbs up")
    r = rows(a).iloc[0]
    assert r["vote"] == 1 and (r["comment"] is None or r["comment"] != r["comment"])


def test_comment_that_is_too_long_or_not_text_is_refused(api):
    a, c, _ = api
    with pytest.raises(NA.ApiError):
        vote(a, c["chain_id"], -1, ["other"], comment="x" * (FB.MAX_COMMENT + 1))
    with pytest.raises(NA.ApiError):
        vote(a, c["chain_id"], -1, ["other"], comment=["list"])
    assert vote(a, c["chain_id"], -1, ["other"], comment="y" * FB.MAX_COMMENT)["ok"]


def test_an_older_table_without_the_comment_column_gets_it(api):
    a, c, _ = api
    vote(a, c["chain_id"], 1)
    con = a.feedback_store()._connect()
    con.cursor().execute("ALTER TABLE bell_feedback DROP COLUMN comment")
    con.close()
    FB._ENSURED.clear()
    vote(a, c["chain_id"], -1, ["other"], comment="after the upgrade")
    assert rows(a).iloc[0]["comment"] == "after the upgrade"
