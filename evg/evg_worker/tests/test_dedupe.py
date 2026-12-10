"""Offline checks for dedupe.py: what counts as the same report (no database)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import dedupe as D


def test_same_page_under_different_spellings_has_one_key():
    base = D.url_key("https://www.dailymirror.lk/breaking-news/Supermoon-to-light-up-Sri-Lanka/108")
    for u in ("http://dailymirror.lk/breaking-news/Supermoon-to-light-up-Sri-Lanka/108/", "https://m.dailymirror.lk/breaking-news/Supermoon-to-light-up-Sri-Lanka/108#comments",
              "https://www.dailymirror.lk/breaking-news/Supermoon-to-light-up-Sri-Lanka/108?utm_source=x&fbclid=abc"):
        assert D.url_key(u) == base
    assert D.url_key("https://example.com/story?id=1") != D.url_key("https://example.com/story?id=2")      # a real query parameter is part of the page
    assert D.url_key("https://example.com/story/amp") == D.url_key("https://example.com/story")


def test_satp_records_are_never_merged_by_url():
    a = D.url_key("https://www.satp.org/terrorist-activity/india-Nov-2026#incident-1", "satp")
    b = D.url_key("https://www.satp.org/terrorist-activity/india-Nov-2026#incident-2", "satp")
    assert a != b


def test_outlet_suffix_is_not_part_of_the_headline():
    assert D.title_key("AI Tools May Shrink Black Friday Discounts | Newsradio 95 WX") == D.title_key("AI Tools May Shrink Black Friday Discounts | KNST AM 790")
    assert D.title_key("Nvidia reinstates Jensen Huang") != D.title_key("Nvidia stock increases after Jensen Huang reinstated")


def test_article_again_in_a_later_run_or_other_lane_is_dropped_and_the_first_is_kept():
    rows = [dict(article_id="raw.scraped_articles:2", lane="gdelt", url="https://x.com/a/", title="A", ingested_at="2026-11-24 10:05"),
            dict(article_id="raw.scraped_articles_trusted:1", lane="trusted", url="https://www.x.com/a", title="A", ingested_at="2026-11-24 10:00"),
            dict(article_id="raw.scraped_articles:3", lane="gdelt", url="https://x.com/b", title="B", ingested_at="2026-11-24 10:06")]
    kept, drops = D.dedupe_articles(rows, {})
    assert {r["article_id"] for r in kept} == {"raw.scraped_articles_trusted:1", "raw.scraped_articles:3"}
    assert drops[0]["article_id"] == "raw.scraped_articles:2" and drops[0]["drop_reason"] == "duplicate_url" and drops[0]["dup_of"] == "raw.scraped_articles_trusted:1"
    # already stored in an earlier run
    kept, drops = D.dedupe_articles(rows[:1], {D.url_key("https://x.com/a"): "raw.scraped_articles:1"})
    assert not kept and drops[0]["dup_of"] == "raw.scraped_articles:1"


def test_cookie_notice_pages_are_not_articles():
    rows = [dict(article_id="a", lane="gdelt", url="https://x.com/1", title="No Cookies | The Cairns Post", ingested_at="1"),
            dict(article_id="b", lane="gdelt", url="https://x.com/2", title="Cookies could cost you | The Times", ingested_at="2")]
    kept, drops = D.dedupe_articles(rows, {})
    assert [r["article_id"] for r in kept] == ["b"] and drops[0]["drop_reason"] == "not_an_article"


def _it(uid, h, url, title, order):
    return dict(item_uid=uid, text_hash=h, host=D.host_key(D.url_key(url)), title_key=D.title_key(title), order=order)


def test_same_story_from_another_outlet_is_a_second_source_and_stays():
    rows = [_it("i1", "h", "https://knst.iheart.com/a", "Black Friday | KNST", 1), _it("i2", "h", "https://wor.iheart.com/a", "Black Friday | WOR", 2)]
    assert D.dedupe_items(rows, {}) == {}


def test_same_passage_on_an_unrelated_page_is_dropped():
    rows = [_it("i1", "h", "https://japanherald.com/x", "Nikkei plunges", 1), _it("i2", "h", "https://newyorktelegraph.com/y", "Maple Leafs rally", 2),
            _it("i3", "h", "https://malaysiasun.com/z", "SMU enhances curriculum", 3)]
    out = D.dedupe_items(rows, {})
    assert set(out) == {"i2", "i3"} and out["i2"] == ("duplicate_text_shared_passage", "i1")


def test_same_passage_from_the_same_outlet_is_dropped_even_with_the_same_headline():
    rows = [_it("i1", "h", "https://satp.org/p#incident-1", "On November 20 police arrested", 1), _it("i2", "h", "https://satp.org/p#update-9", "On November 20 police arrested", 2)]
    assert D.dedupe_items(rows, {}) == {"i2": ("duplicate_text_same_outlet", "i1")}


def test_earlier_stored_items_win_and_the_known_table_is_not_changed():
    known = {"h": [("x.com", "story", "old")]}
    out = D.dedupe_items([_it("new", "h", "https://x.com/again", "Story", 5)], known)
    assert out == {"new": ("duplicate_text_same_outlet", "old")} and known == {"h": [("x.com", "story", "old")]}


def test_text_hash_ignores_case_punctuation_and_spacing():
    assert D.text_hash("Police  arrested 5, in Trenton.") == D.text_hash("police arrested 5 in trenton")
    assert D.text_hash("") is None
