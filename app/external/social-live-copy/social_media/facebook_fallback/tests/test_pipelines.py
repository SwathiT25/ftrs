import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from extractor import embedded, parser
from extractor.comments import enrich_from_json, normalize_comments
from extractor.detail import apply_detail
from extractor.downloader import FetchResult, MediaDownloader
from extractor.pipelines import listed_profiles, pipeline_cfg, profile_of_url
from extractor.schema import new_record, post_media, set_post_media
from extractor.storage import PostStore, merge_records
from extractor.timeparse import parse_fb_time, set_timestamp, ts_rank
from tests.test_core import NOW, SRC, comments_raw, feed_raw, validate

NOW_DT = datetime(2026, 10, 30, 10, 0, 0, tzinfo=timezone.utc)


class TimeParseTests(unittest.TestCase):
    def check(self, text, iso, exact=False):
        r = parse_fb_time(text, NOW_DT)
        self.assertIsNotNone(r, text)
        self.assertEqual((r.iso, r.exact), (iso, exact), text)

    def test_relative(self):
        self.check("Just now", "2026-10-30T10:00:00Z")
        self.check("5m", "2026-10-30T09:55:00Z")
        self.check("23h", "2026-10-29T11:00:00Z")
        self.check("23 hrs", "2026-10-29T11:00:00Z")
        self.check("4 days ago", "2026-10-26T10:00:00Z")
        self.check("2w", "2026-10-16T10:00:00Z")
        self.check("an hour ago", "2026-10-30T09:00:00Z")

    def test_absolute(self):
        self.check("14 July 2026", "2026-07-14T00:00:00Z")
        self.check("July 14, 2026", "2026-07-14T00:00:00Z")
        self.check("Yesterday at 3:15 PM", "2026-10-29T15:15:00Z")
        self.check("Tuesday at 9:30 AM", "2026-10-27T09:30:00Z")
        self.check("Tuesday, October 27, 2026 at 9:30 AM", "2026-10-27T09:30:00Z", exact=True)

    def test_year_inference(self):
        self.check("14 Jan", "2026-01-14T00:00:00Z")                         # this year
        r = parse_fb_time("27 December", NOW_DT)                              # would be in the future -> last year
        self.assertEqual(r.iso, "2025-12-27T00:00:00Z")

    def test_garbage(self):
        self.assertIsNone(parse_fb_time("hello world", NOW_DT))
        self.assertIsNone(parse_fb_time("", NOW_DT))


class TimestampPipelineTests(unittest.TestCase):
    def test_search_accessibility_label_is_used_for_cutoff(self):
        raw = {"ariaLabels": ["2 days ago"]}
        iso, exact, source = parser.resolve_published(raw, NOW_DT)
        self.assertEqual(iso, "2026-10-28T10:00:00Z")
        self.assertFalse(exact)
        self.assertEqual(source, "2 days ago")

    def test_search_card_header_date_is_used_for_cutoff(self):
        raw = {"fullText": "Scramble Magazine\n7 December 2025\nOld post text"}
        iso, exact, source = parser.resolve_published(raw, NOW_DT)
        self.assertEqual(iso, "2025-12-07T00:00:00Z")
        self.assertFalse(exact)
        self.assertEqual(source, "7 December 2025")

    def test_estimated_then_exact_then_not_downgraded(self):
        raw = feed_raw()
        raw["tsText"] = "23h"
        rec = parser.build_record(raw, SRC, NOW)
        self.assertEqual(ts_rank(rec["timestamp"], rec["extraction"]["warnings"]), 1)
        self.assertTrue(rec["timestamp"].startswith("2026-10-27T10:43"))
        self.assertTrue(set_timestamp(rec, "2026-10-27T10:20:11Z", True, "page data"))     # exact replaces estimate
        self.assertEqual(rec["timestamp"], "2026-10-27T10:20:11Z")
        self.assertEqual(rec["extraction"]["warnings"], [])
        self.assertFalse(set_timestamp(rec, "2026-10-20T00:00:00Z", False, "1w"))          # estimate never replaces exact

    def test_store_keeps_best_timestamp(self):
        raw = feed_raw()
        raw["tsText"] = "23h"
        a = parser.build_record(raw, SRC, NOW)
        b = parser.build_record(feed_raw(), SRC, "2026-10-29T00:00:00Z")       # later pass, no time text -> fallback
        merged = merge_records(a, b)
        self.assertEqual(merged["timestamp"], a["timestamp"])
        self.assertTrue(any(w.startswith("timestamp estimated") for w in merged["extraction"]["warnings"]))
        self.assertFalse(any(w.startswith("timestamp unavailable") for w in merged["extraction"]["warnings"]))


FB_JSON = {"require": [["x", [{"__bbox": {"result": {"data": {"node": {"story": {
    "creation_time": 1793181000, "wwwURL": "https://www.facebook.com/sipri.org/posts/pfbid02fUNH6",
    "actors": [{"__typename": "Page", "id": "1000123", "name": "SIPRI", "url": "https://www.facebook.com/sipri.org",
                "is_verified": True, "profile_picture": {"uri": "https://scontent/x.jpg"}}],
    "feedback": {"reaction_count": {"count": 7}, "i18n_share_count": "2", "comment_rendering_instance": {},
                 "comments_count_summary_renderer": {"feedback": {"total_comment_count": 3}},
                 "top_reactions": {"edges": [
                     {"reaction_count": 5, "node": {"id": "1635855486666999", "localized_name": "Like"}},
                     {"reaction_count": 2, "node": {"id": "1678524932434102", "localized_name": "Love"}}]},
                 "video_view_count": 1200},
    "attachments": [{"media": {"playable_url": "https://video.fbcdn.net/sd.mp4",
                               "playable_url_quality_hd": "https://video.fbcdn.net/hd.mp4"}}],
    "comments": [{"legacy_fbid": "C1", "created_time": 1793182000,
                  "author": {"id": "1000", "name": "Rahim", "profile_picture_depth_0": {"uri": "https://p/r.jpg"}},
                  "body": {"text": "Very important"}}]}}}}}}]]]}


class EmbeddedTests(unittest.TestCase):
    def mined(self):
        html = '<script type="application/json" data-sjs>' + json.dumps(FB_JSON) + "</script>"
        return embedded.mine_post(embedded.objects_from(["for (;;);" + json.dumps({"data": {}})], html), "pfbid02fUNH6")

    def test_mines_exact_values(self):
        m = self.mined()
        self.assertEqual((m["reactions_count"], m["comments_count"], m["shares_count"], m["video_views"]), (7, 3, 2, 1200))
        self.assertEqual(m["reactions_breakdown"], {"like": 5, "love": 2})
        self.assertEqual(m["creation_time"], "2026-10-28T09:50:00Z")
        self.assertEqual(m["video_files"]["hd"], "https://video.fbcdn.net/hd.mp4")
        self.assertEqual(m["author"]["id"], "1000123")

    def test_mines_post_feedback_without_reaction_split(self):
        payload = json.loads(json.dumps(FB_JSON))
        feedback = payload["require"][0][1][0]["__bbox"]["result"]["data"]["node"]["story"]["feedback"]
        feedback.pop("top_reactions")
        html = '<script type="application/json" data-sjs>' + json.dumps(payload) + "</script>"
        m = embedded.mine_post(embedded.objects_from([], html), "pfbid02fUNH6")
        self.assertEqual((m["reactions_count"], m["comments_count"], m["shares_count"]), (7, 3, 2))

    def test_detail_fills_split_timestamp_ids_and_zeros(self):
        rec = parser.build_record(feed_raw(), SRC, NOW)
        rec["reactions_count"] = 1                                    # what the page text said
        detail = {"raw": None, "comments_raw": comments_raw(), "logged_in": True, "login_wall": False,
                  "reaction_tabs": [], "video_urls": [], "warnings": [], "embedded": self.mined()}
        apply_detail(rec, detail, {"collect_comments": True}, NOW)
        self.assertEqual(rec["reactions_count"], 7)
        self.assertEqual(rec["reactions"], {"like": 5, "love": 2, "care": 0, "haha": 0, "wow": 0, "sad": 0, "angry": 0})
        self.assertEqual((rec["comments_count"], rec["shares_count"]), (3, 2))
        self.assertEqual(rec["timestamp"], "2026-10-28T09:50:00Z")      # exact time from page data
        self.assertEqual(rec["extraction"]["warnings"], [])
        self.assertEqual(rec["author_id"], "1000123")
        self.assertTrue(rec["is_verified"])
        self.assertFalse(rec["extraction"]["counts_abbreviated"])
        self.assertEqual(validate(rec), [])

    def test_incomplete_split_is_not_padded_with_zeros(self):
        rec = parser.build_record(feed_raw(), SRC, NOW)
        emb = self.mined()
        emb["reactions_count"] = 10                                    # split only explains 7 of 10
        apply_detail(rec, {"raw": None, "comments_raw": [], "logged_in": True, "login_wall": False,
                           "reaction_tabs": [], "video_urls": [], "warnings": [], "embedded": emb}, {}, NOW)
        self.assertEqual(rec["reactions"]["like"], 5)
        self.assertIsNone(rec["reactions"]["care"])

    def test_reaction_labels_on_screen(self):
        raw = feed_raw()
        raw["ariaLabels"] = ["Like: 5 people", "Love: 2 people", "Share"]
        rec = parser.build_record(raw, SRC, NOW)
        self.assertEqual((rec["reactions"]["like"], rec["reactions"]["love"]), (5, 2))

    def test_combined_comment_and_share_footer(self):
        raw = feed_raw()
        raw["fullText"] = "SIPRI\n214\n2 comments 6 shares"
        rec = parser.build_record(raw, SRC, NOW)
        self.assertEqual((rec["reactions_count"], rec["comments_count"], rec["shares_count"]), (214, 2, 6))

    def test_reaction_total_cannot_be_less_than_visible_breakdown(self):
        raw = feed_raw()
        raw["fullText"] = "SIPRI\n1 comment"
        raw["ariaLabels"] = ["Like: 177 people", "Love: 63 people"]
        rec = parser.build_record(raw, SRC, NOW)
        self.assertEqual(rec["reactions_count"], 240)

    def test_compact_unlabeled_footer_order(self):
        raw = feed_raw()
        raw["fullText"] = "SIPRI\n4.2K\n192\n243\nMost relevant"
        rec = parser.build_record(raw, SRC, NOW)
        self.assertEqual((rec["reactions_count"], rec["comments_count"], rec["shares_count"]), (4200, 192, 243))

    def test_comment_enrichment(self):
        cs = normalize_comments(comments_raw(), now=NOW_DT)
        self.assertIsNotNone(cs[0]["published_at"])                    # estimated from "3d"
        cs[0]["comment_id"] = "C1"
        enrich_from_json(cs, self.mined()["comments"])
        self.assertEqual(cs[0]["published_at"], "2026-10-28T10:06:40Z")  # exact
        self.assertEqual(cs[0]["author"]["id"], "1000")


class EmojiAndCaptionTests(unittest.TestCase):
    def test_emoji_pictures_are_media_only_when_enabled(self):
        raws = comments_raw()
        raws[0]["emoji"] = [{"url": "https://static.xx.fbcdn.net/images/emoji.php/v9/tabc/2/16/1f600.png", "alt": "\U0001F600"}]
        off = normalize_comments(raws, include_emoji=False)
        on = normalize_comments(raws, include_emoji=True)
        self.assertEqual(len(off[0]["media"]), 0)
        self.assertEqual((on[0]["media"][0]["type"], on[0]["media"][0]["alt_text"]), ("sticker", "\U0001F600"))

    def test_emoji_saved_once_in_shared_folder(self):
        url = "https://static.xx.fbcdn.net/images/emoji.php/v9/tabc/2/16/1f600.png"
        calls = []

        def fake(u, mb):
            calls.append(u)
            return FetchResult(True, 200, "image/png", b"PNG")

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            rec = parser.build_record(feed_raw(), SRC, NOW)
            rec["comments"] = normalize_comments(comments_raw())
            for c in rec["comments"][:2]:
                c["media"] = [{"type": "sticker", "url": url, "thumbnail_url": None, "alt_text": "x", "video_files": None}]
            dl = MediaDownloader(fake, root, {"download_emojis": True})
            dl.download_for_record(rec)
            dl.download_for_record(rec)
            files = [p.relative_to(root).as_posix() for p in root.rglob("*.png") if "emojis" in p.as_posix()]
            self.assertEqual(len(files), 1)
            self.assertEqual(calls.count(url), 1)
            calls.clear()
            MediaDownloader(fake, root / "other", {"download_emojis": False}).download_for_record(rec)
            self.assertNotIn(url, calls)                              # switch off -> emoji pictures are not fetched

    def test_post_without_caption_is_kept(self):
        raw = feed_raw(text="")
        rec = parser.build_record(raw, SRC, NOW)
        self.assertIsNotNone(rec)
        self.assertIsNone(rec["post_text"])
        self.assertEqual(validate(rec), [])


class PipelineHelperTests(unittest.TestCase):
    def test_profile_of_url(self):
        self.assertEqual(profile_of_url("https://www.facebook.com/ASPI.org/posts/pfbid0abc?x=1"), "https://www.facebook.com/aspi.org")
        self.assertEqual(profile_of_url("https://www.facebook.com/profile.php?id=123&sk=x"), "https://www.facebook.com/profile.php?id=123")
        self.assertIsNone(profile_of_url("https://example.org/x"))

    def test_listed_profiles_and_cfg_merge(self):
        srcs = [{"url": "https://www.facebook.com/ASPI.org/"}, {"url": "https://www.facebook.com/profile.php?id=99"}]
        self.assertEqual(listed_profiles(srcs), {"https://www.facebook.com/aspi.org", "https://www.facebook.com/profile.php?id=99"})
        cfg = {"max_scrolls": 12, "profile": {"max_scrolls": 80}, "keyword": {"window_hours": 24}}
        self.assertEqual(pipeline_cfg(cfg, "profile")["max_scrolls"], 80)
        self.assertEqual(pipeline_cfg(cfg, "keyword")["max_scrolls"], 12)
        self.assertNotIn("profile", pipeline_cfg(cfg, "keyword"))

    def test_search_url_is_recent_posts_filter(self):
        import base64
        from urllib.parse import parse_qs, urlparse
        from extractor.browser import FacebookBrowser
        u = FacebookBrowser.search_url("Chinese warship #x")
        q = parse_qs(urlparse(u).query)
        self.assertEqual(q["q"], ["Chinese warship #x"])
        flt = json.loads(base64.b64decode(q["filters"][0]))
        self.assertIn("recent_posts:0", flt)

    def test_keyword_search_submits_through_facebook_search_box(self):
        from extractor.browser import FacebookBrowser

        class Box:
            def __init__(self):
                self.filled = None
                self.pressed = None

            def count(self):
                return 1

            @property
            def first(self):
                return self

            def is_visible(self):
                return True

            def fill(self, value):
                self.filled = value

            def press(self, value):
                self.pressed = value

        class Page:
            def __init__(self, box):
                self.box = box
                self.url = "https://www.facebook.com/"

            def locator(self, selector):
                return self.box

            def wait_for_timeout(self, _):
                pass

        browser = FacebookBrowser.__new__(FacebookBrowser)
        browser._goto = lambda page, url: setattr(page, "url", url)
        browser._dismiss_popups = lambda page: None
        box = Box()
        page = Page(box)
        meta = {"search_url": "", "warnings": []}
        browser._search_from_facebook_box(page, "scramblemagazine", {"initial_wait_ms": 0}, meta)
        self.assertEqual(box.filled, "scramblemagazine")
        self.assertEqual(box.pressed, "Enter")
        self.assertEqual(meta["warnings"], [])

    def test_keyword_union_across_searches(self):
        with tempfile.TemporaryDirectory() as d:
            s = PostStore(Path(d) / "k.json")
            a = parser.build_record(feed_raw(), SRC, NOW)
            a.update(keywords=["navy"], matched_keyword_ids=[1], category=["maritime"])
            b = parser.build_record(feed_raw(), SRC, NOW)
            b.update(keywords=["port"], matched_keyword_ids=[2], category=["maritime"])
            s.add(a)
            s.add(b)
            rec = s.find(a)
            self.assertEqual(rec["keywords"], ["navy", "port"])
            self.assertEqual(len(s), 1)

    def test_store_does_not_merge_different_verified_posts_with_same_text(self):
        with tempfile.TemporaryDirectory() as d:
            s = PostStore(Path(d) / "k.json", require_permalink=True)
            a = parser.build_record({**feed_raw(text="same caption"),
                                     "postLink": "https://www.facebook.com/page/posts/111"}, SRC, NOW)
            b = parser.build_record({**feed_raw(text="same caption"),
                                     "postLink": "https://www.facebook.com/page/posts/222"}, SRC, NOW)
            self.assertEqual(s.add(a), "added")
            self.assertEqual(s.add(b), "added")
            self.assertEqual(len(s), 2)
            self.assertEqual({r["post_id"] for r in s.records()}, {"111", "222"})


if __name__ == "__main__":
    unittest.main()
