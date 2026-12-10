"""Unit tests for the Playwright monitor's pure logic (no browser, no DB)."""
from datetime import datetime, timedelta

from scraper.keywords import load_keywords
from scraper.parsing import canon_url, items_from_dom, merge_items, walk_json
from scraper.posts import drop_same_title, evaluate_item, merge_by_url
from utils.baidu_video_db_insert import build_row

KW = {"keyword": "pakistan", "group": "pakistan", "lang": "en"}


def card(*lines, href="https://haokan.baidu.com/v?vid=111&pd=x"):
    return {"href": href, "title": "", "text": "\n".join(lines)}


# ---- the bug seen in the first real run ------------------------------------------

def test_headline_containing_today_is_not_the_publish_time():
    rows = [card("04:29", "联合早报今天报道。", "发布时间：6个月前播放量：105次播放", "视频作者：小菲热聊")]
    (it,) = items_from_dom(rows)
    assert it["title"] == "联合早报今天报道。"            # not the metadata line
    assert it["author"] == "小菲热聊" and it["views"] == 105 and it["duration"] == "04:29"
    assert it["time_raw"] == "6个月前"
    action, _ = evaluate_item(it, KW, hours=24, keep_unknown=False)
    assert action == "stale"                               # was wrongly kept as "0 hours old"


def test_fresh_video_is_kept_with_parsed_time():
    (it,) = items_from_dom([card("01:00", "海军演习最新消息", "发布时间：3小时前播放量：1.2万次播放", "视频作者：x")])
    it["source"] = "haokan"
    action, post = evaluate_item(it, KW, hours=24, keep_unknown=False)
    assert action == "keep" and post["viewCount"] == 12000
    assert post["posted_time_precision"] == "hour" and post["title"] == "海军演习最新消息"
    assert post["source"] == "好看视频" and post["domain"] == "haokan.baidu.com"
    assert post["keywords_matched"] == ["pakistan"] and post["Platform"] == "Baidu Video"
    row = build_row(post)                                  # the DB layer accepts it unchanged
    assert row["view_count"] == 12000 and row["duration_seconds"] == 60 and row["posted_time"] is not None


def test_no_time_is_dropped_unless_keep_unknown():
    (it,) = items_from_dom([card("海军演习最新消息")])
    assert evaluate_item(it, KW, hours=24, keep_unknown=False)[0] == "undated"
    action, post = evaluate_item(it, KW, hours=24, keep_unknown=True)
    assert action == "keep" and post["posted_time"] is None


def test_date_only_values_use_end_of_day_so_fresh_items_are_not_lost():
    now = datetime(2026, 10, 24, 6, 0)                     # 14:00 CST
    (it,) = items_from_dom([card("某个标题在这里", "发布时间：10月24日播放量：5次播放")], reference=now)
    assert evaluate_item(it, KW, hours=24, keep_unknown=False, now=now)[0] == "keep"
    (old,) = items_from_dom([card("某个标题在这里", "发布时间：10月20日播放量：5次播放")], reference=now)
    assert evaluate_item(old, KW, hours=24, keep_unknown=False, now=now)[0] == "stale"


def test_baidu_tab_card_with_time_line():
    row = {"href": "https://www.baidu.com/link?url=abc", "title": "印度海军新舰下水",
           "text": "印度海军新舰下水\n好看视频 · 5分钟前\n02:10"}
    (it,) = items_from_dom([row])
    assert it["title"] == "印度海军新舰下水" and it["time_raw"] == "5分钟前" and it["duration"] == "02:10"


# ---- JSON capture + merge --------------------------------------------------------

def test_json_and_dom_items_are_merged_by_vid():
    out = []
    walk_json({"data": {"list": [{"title": "海军新闻视频", "vid": "123456789",
                                  "publish_time": "2小时前", "duration": "03:00"}]}}, out)
    dom = items_from_dom([card("03:00", "海军新闻视频", "视频作者：作者A", href="https://haokan.baidu.com/v?vid=123456789&pd=1")])
    (m,) = merge_items(out + dom)
    assert m["url"] == "https://haokan.baidu.com/v?vid=123456789"
    assert m["time"] is not None and m["author"] == "作者A"


def test_duration_in_seconds_is_not_mistaken_for_epoch():
    out = []
    walk_json({"title": "标题标题", "vid": "abcdef12", "time": 1828}, out)
    assert out[0]["time"] is None


def test_canon_url():
    assert canon_url("https://haokan.baidu.com/v?vid=42&pd=a#x") == "https://haokan.baidu.com/v?vid=42"
    assert canon_url("https://www.baidu.com/link?url=abc#frag") == "https://www.baidu.com/link?url=abc"


# ---- dedupe ----------------------------------------------------------------------

def test_merge_by_url_unions_keywords():
    a = {"url": "u1", "keywords_matched": ["a"], "categories_matched": ["x"], "author": None}
    b = {"url": "u1", "keywords_matched": ["b"], "categories_matched": ["x"], "author": "me"}
    (m,) = merge_by_url([a, b])
    assert m["keywords_matched"] == ["a", "b"] and m["categories_matched"] == ["x"] and m["author"] == "me"


def test_same_title_reposts_dropped_but_short_titles_kept():
    recs = [{"title": "中国海军新型驱逐舰最新消息"}, {"title": "中国海军新型驱逐舰最新消息！"},
            {"title": "新闻"}, {"title": "新闻"}]
    kept, dropped = drop_same_title(recs)
    assert dropped == 1 and len(kept) == 3


# ---- keywords --------------------------------------------------------------------

def test_load_keywords_real_files():
    kws = load_keywords("both")
    assert len(kws) > 500 and kws[0]["lang"] == "zh"        # Chinese first
    assert {k["lang"] for k in load_keywords("zh")} == {"zh"}
    assert all(g in k["group"].lower() for k in load_keywords("both", "pakistan") for g in ["pakistan"])
    assert len({k["keyword"].lower() for k in kws}) == len(kws)
