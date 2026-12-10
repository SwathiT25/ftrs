import json
import tempfile
import unittest
from pathlib import Path

from extractor import parser
from extractor.classifier import KeywordClassifier
from extractor.comments import normalize_comments
from extractor.dedupe import canonical_media_key, collapse_repeated_text, is_ui_asset
from extractor.detail import apply_detail
from extractor.downloader import FetchResult, MediaDownloader
from extractor.metrics import KeywordStats, summarize
from extractor.schema import new_record, post_media, upgrade_record
from extractor.storage import PostStore

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "schema" / "consolidated_facebook_metadata_schema.json").read_text())
SRC = {"id": 36, "url": "https://www.facebook.com/sipri.org", "name": "SIPRI"}
NOW = "2026-10-28T09:43:32Z"

BODY = ("There is a widening gap between the ODA provided by major donor countries and needs.\n"
        "Read the report\n https://doi.org/10.55163/TATE9489\nRead the press release\n https://bit.ly/4kidA1t")
IMG_A = "https://scontent.fblr3-2.fna.fbcdn.net/v/t39.99422-6/866458214_1462239332455293_n.png?stp=dst-jpg&oh=AAA&oe=1"
IMG_B = "https://scontent.fblr3-2.fna.fbcdn.net/v/t39.99422-6/866458214_1462239332455293_n.png?stp=dst-jpg&oh=BBB&_nc_gid=2"


def validate(rec):
    import jsonschema
    errs = list(jsonschema.Draft7Validator(SCHEMA).iter_errors(rec))
    return [f"{'/'.join(map(str, e.path))}: {e.message}" for e in errs]


def feed_raw(text=BODY + "\n" + BODY, images=None):
    """What the OLD code captured for the SIPRI post: doubled text, one image twice."""
    return {
        "text": text, "postLink": "https://www.facebook.com/sipri.org/posts/pfbid02fUNH6s2yR45?__cft__[0]=x",
        "fullText": "SIPRI\n7\n2 shares", "ariaLabels": [],
        "messageLinks": [{"href": "https://doi.org/10.55163/TATE9489", "text": "x"},
                         {"href": "https://doi.org/10.55163/TATE9489", "text": "x"},
                         {"href": "https://bit.ly/4kidA1t", "text": "y"}],
        "author": {"name": "SIPRI", "href": "https://www.facebook.com/sipri.org?__tn__=x",
                   "avatar": "https://s/a.jpg", "verified": None},
        "images": images if images is not None else [{"src": IMG_A, "alt": "May be a graphic of text", "w": 526},
                                                     {"src": IMG_B, "alt": "May be a graphic of text", "w": 900}],
        "videos": [],
    }


def comments_raw():
    def c(label, name, href, text, time_href, time_text, media=None, aria=None):
        return {"label": label, "isReply": label.startswith("Reply"), "authorName": name, "authorHref": href,
                "avatar": "https://s/p.jpg", "verified": False, "textBlocks": text, "mentions": [],
                "timeText": time_text, "timeHref": time_href, "media": media or [], "ariaLabels": aria or [], "lines": []}
    return [
        c("Comment by Rahim 3d", "Rahim", "https://www.facebook.com/profile.php?id=1000&__cft__=z",
          ["Very important", "Top fan"], "https://www.facebook.com/p?comment_id=C1", "3d", aria=["Like: 5 people"]),
        c("Reply by Karim to Rahim's comment 2d", "Karim", "https://www.facebook.com/karim.99", ["Agree"],
          "https://www.facebook.com/p?comment_id=C1&reply_comment_id=R1", "2d",
          media=[{"kind": "image", "url": "https://i.fbcdn.net/c.jpg?oh=1", "alt": ""},
                 {"kind": "image", "url": "https://i.fbcdn.net/c.jpg?oh=2", "alt": ""},      # same file again
                 {"kind": "image", "url": "https://media.giphy.com/x.gif", "alt": "GIF"}]),
        c("Comment by Mary 1d", "Mary", "https://www.facebook.com/mary", [], "https://www.facebook.com/p?comment_id=C2", "1d",
          media=[{"kind": "video", "url": "https://www.facebook.com/reel/99/"}]),
    ]


class DedupeTests(unittest.TestCase):
    def test_text_repeated_is_collapsed(self):
        self.assertEqual(collapse_repeated_text(BODY + "\n" + BODY), BODY)
        self.assertEqual(collapse_repeated_text(BODY), BODY)
        self.assertEqual(collapse_repeated_text("ha\nha"), "ha\nha")             # too short to be a repeat

    def test_same_image_different_query(self):
        self.assertEqual(canonical_media_key(IMG_A), canonical_media_key(IMG_B))

    def test_post_text_once_and_image_once(self):
        rec = parser.build_record(feed_raw(), SRC, NOW)
        self.assertEqual(rec["post_text"], BODY)
        self.assertEqual(rec["attachments_url"], [IMG_B])                         # widest variant, once
        self.assertEqual(rec["images_count"], 1)
        self.assertEqual(len(rec["media_items"]), 1)
        self.assertEqual(rec["links_in_text"], ["https://doi.org/10.55163/TATE9489", "https://bit.ly/4kidA1t"])

    def test_old_output_is_repaired_on_load(self):
        """Your pasted v2 record: text twice, same image twice, images_count 2."""
        old = {"schema_version": "2.0", "platform": "Facebook", "post_id": "pfbid02fUNH6s2yR45", "post_type": "photo",
               "post_url": "https://www.facebook.com/sipri.org/posts/pfbid02fUNH6s2yR45", "source_id": 36,
               "source_url": SRC["url"], "page_name": "SIPRI",
               "author": {"id": None, "name": "SIPRI", "url": SRC["url"], "profile_picture_url": None, "is_verified": None},
               "post_text": BODY + "\n" + BODY, "hashtags": [], "mentions": [], "links_in_text": ["a", "a"],
               "published_at": None, "collected_at": NOW,
               "engagement": {"reactions_count": 7, "reactions_breakdown": {}, "comments_count": None,
                              "shares_count": 2, "video_views_count": None},
               "media": {"images_count": 2, "videos_count": None, "items": [
                   {"type": "image", "url": IMG_A, "thumbnail_url": None, "alt_text": "x", "video_files": None},
                   {"type": "image", "url": IMG_B, "thumbnail_url": None, "alt_text": "x", "video_files": None}]},
               "attachments": {"external_link": None, "shared_post": None, "event": None}, "group": None,
               "comments": [], "matched_keywords": ["SIPRI"], "matched_keyword_ids": [110], "category": ["research_media"],
               "extraction": {"detail_page_visited": True, "logged_in": False, "comments_status": "unavailable",
                              "comments_extracted_count": 0, "counts_abbreviated": None, "warnings": [], "updated_at": NOW}}
        new = upgrade_record(old)
        self.assertEqual(new["post_text"], BODY)
        self.assertEqual(len(new["attachments_url"]), 1)
        self.assertEqual(new["images_count"], 1)
        self.assertEqual(new["links_in_text"], ["a"])
        self.assertEqual((new["reactions_count"], new["shares_count"], new["keywords"]), (7, 2, ["SIPRI"]))
        self.assertEqual(validate(new), [])


LOGIN_IMG = "https://static.xx.fbcdn.net/rsrc.php/yb/r/HpEiFYDux5j.webp"


class LoginWallTests(unittest.TestCase):
    """Regression for the 'Log in to Facebook' page being treated as post content."""

    def test_ui_asset_is_not_media(self):
        self.assertTrue(is_ui_asset(LOGIN_IMG))
        rec = parser.build_record(feed_raw(images=[{"src": LOGIN_IMG, "alt": "", "w": 400}]), SRC, NOW)
        self.assertEqual(rec["attachments_url"], [])

    def test_polluted_record_is_cleaned_on_load(self):
        rec = parser.build_record(feed_raw(), SRC, NOW)
        rec["attachments_type"].append("image")
        rec["attachments_url"].append(LOGIN_IMG)
        rec["attachments_captions"].append(None)
        rec["media_items"].append({"thumbnail_url": None, "alt_text": None, "video_files": None})
        rec["images_count"] = 2
        fixed = upgrade_record(rec)
        self.assertNotIn(LOGIN_IMG, fixed["attachments_url"])
        self.assertEqual(len(fixed["attachments_url"]), 1)
        self.assertEqual(fixed["images_count"], 1)

    def test_login_wall_changes_nothing_and_is_retried(self):
        from main import needs_detail
        rec = parser.build_record(feed_raw(), SRC, NOW)
        before_text, before_urls = rec["post_text"], list(rec["attachments_url"])
        detail = {"raw": {**feed_raw(), "text": "Log in to Facebook Explore the things you love",
                          "images": [{"src": LOGIN_IMG, "alt": "", "w": 400}]},
                  "comments_raw": [], "logged_in": False, "login_wall": True, "reaction_tabs": [],
                  "video_urls": [], "warnings": ["login page"]}
        apply_detail(rec, detail, {"collect_comments": True}, NOW)
        self.assertEqual(rec["post_text"], before_text)
        self.assertEqual(rec["attachments_url"], before_urls)
        self.assertFalse(rec["extraction"]["detail_page_visited"])
        self.assertEqual(rec["extraction"]["comments_status"], "unavailable")
        self.assertTrue(needs_detail(rec, {"collect_details": True}))          # retried once logged in
        self.assertEqual(validate(rec), [])

    def test_logged_in_detail_is_not_repeated_within_a_day(self):
        from main import needs_detail
        from datetime import datetime, timezone
        rec = parser.build_record(feed_raw(), SRC, NOW)
        rec["extraction"].update(detail_page_visited=True, logged_in=True,
                                 updated_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
        self.assertFalse(needs_detail(rec, {"collect_details": True, "redetail_after_hours": 24}))


class SessionTests(unittest.TestCase):
    def test_user_agent_is_cleaned(self):
        from extractor.session import clean_user_agent
        self.assertEqual(clean_user_agent("Mozilla/5.0 HeadlessChrome/156.0 Safari/537.36"),
                         "Mozilla/5.0 Chrome/156.0 Safari/537.36")


class SchemaTests(unittest.TestCase):
    def test_template_matches_uploaded_schema(self):
        self.assertEqual(list(new_record()), list(SCHEMA["properties"]))
        self.assertEqual(validate(new_record()), [])

    def test_feed_record_is_valid(self):
        rec = parser.build_record(feed_raw(), SRC, NOW)
        self.assertEqual(validate(rec), [])
        self.assertEqual(rec["post_id"], "pfbid02fUNH6s2yR45")
        self.assertEqual(rec["reactions_count"], 7)
        self.assertEqual(rec["timestamp"], NOW)                                   # never null: scrape-time fallback...
        self.assertTrue(any(w.startswith("timestamp unavailable") for w in rec["extraction"]["warnings"]))  # ...but flagged
        self.assertEqual(rec["attachments_type"], ["image"])
        self.assertEqual(rec["followers_list"], [])


class ParserTests(unittest.TestCase):
    def test_page_stats(self):
        self.assertEqual(parser.parse_page_stats(["SIPRI", "12K followers", "34 following"]),
                         {"followers_count": 12000, "following_count": 34})
        self.assertEqual(parser.parse_page_stats(["nothing"])["followers_count"], None)

    def test_page_stats_land_on_record(self):
        rec = parser.build_record(feed_raw(), SRC, NOW, {"followers_count": 12000, "following_count": None})
        self.assertEqual(rec["followers_count"], 12000)

    def test_video_poster_not_counted_as_image(self):
        raw = feed_raw(images=[{"src": "https://x.fbcdn.net/v/poster.jpg?a=1", "alt": "", "w": 500}])
        raw["videos"] = [{"src": None, "poster": "https://x.fbcdn.net/v/poster.jpg?a=2"}]
        rec = parser.build_record(raw, SRC, NOW)
        self.assertEqual(rec["attachments_type"], ["video"])
        self.assertEqual(rec["videos_count"], 1)
        self.assertIsNone(rec["images_count"])

    def test_misc(self):
        self.assertEqual(parser.parse_count("1.2K"), 1200)
        self.assertEqual(parser.parse_absolute_datetime("Tuesday, October 27, 2026 at 9:30 AM"), "2026-10-27T09:30:00Z")
        self.assertIsNone(parser.parse_absolute_datetime("2h"))
        total, b = parser.parse_reaction_tabs([{"label": "All, 8.6K", "text": "", "alts": []},
                                               {"label": "", "text": "7.1K", "alts": ["Like"]}])
        self.assertEqual((total, b["like"]), (8600, 7100))


class ClassifierTests(unittest.TestCase):
    def setUp(self):
        self.c = KeywordClassifier.from_file(ROOT / "keywords.json")

    def test_keywords(self):
        self.assertEqual(len(self.c), 175)
        r = self.c.classify("SIPRI report: People’s Liberation Army #ScrambleMagazine")
        self.assertIn("People's Liberation Army", r["keywords"])
        self.assertIn("scramblemagazine", r["keywords"])
        self.assertEqual(len(r["keywords"]), len(r["matched_keyword_ids"]))
        self.assertEqual(self.c.classify("a strong relationship")["keywords"], [])


class CommentTests(unittest.TestCase):
    def test_comments_and_media_once(self):
        top, reply, vid = normalize_comments(comments_raw())
        self.assertEqual(top["text"], "Very important")
        self.assertEqual(top["author"]["id"], "1000")
        self.assertEqual(reply["parent_comment_id"], "C1")
        self.assertEqual([m["type"] for m in reply["media"]], ["image", "gif"])   # c.jpg listed once
        self.assertEqual(vid["media"][0]["type"], "video")
        self.assertEqual(top["replies_count"], 1)

    def test_duplicate_comment_dropped(self):
        raws = comments_raw()
        self.assertEqual(len(normalize_comments(raws + [dict(raws[0])])), 3)

    def test_anonymize(self):
        cs = normalize_comments(comments_raw(), anonymize=True)
        self.assertTrue(cs[0]["author"]["id"].startswith("user_"))
        self.assertIsNone(cs[0]["author"]["name"])


class DetailAndStoreTests(unittest.TestCase):
    def detailed(self):
        rec = parser.build_record(feed_raw(), SRC, NOW)
        rec.update(keywords=["SIPRI"], matched_keyword_ids=[110], category=["research_media"])
        detail = {"raw": feed_raw(), "comments_raw": comments_raw(), "logged_in": True, "login_wall": False,
                  "reaction_tabs": [{"label": "Like 5", "text": "", "alts": []}], "video_urls": [], "warnings": []}
        apply_detail(rec, detail, {"collect_comments": True}, NOW)
        return rec

    def test_detail_keeps_text_and_images_once(self):
        rec = self.detailed()
        self.assertEqual(rec["post_text"], BODY)
        self.assertEqual(len(rec["attachments_url"]), 1)
        self.assertEqual(rec["images_count"], 1)
        self.assertEqual(rec["reactions"]["like"], 5)
        self.assertEqual(len(rec["comments"]), 3)
        self.assertEqual(validate(rec), [])

    def test_store_never_duplicates(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "m.json"
            s = PostStore(p)
            self.assertEqual(s.add(self.detailed()), "added")
            feed_only = parser.build_record(feed_raw(), SRC, "2026-10-29T00:00:00Z")
            feed_only.update(keywords=["SIPRI"], matched_keyword_ids=[110], category=["research_media"])
            self.assertIn(s.add(feed_only), ("unchanged", "updated"))
            # A different verified post URL must not merge by text alone: the
            # old behavior could pair the first post's URL with the second
            # post's metadata.
            other = parser.build_record({**feed_raw(), "postLink": "https://www.facebook.com/sipri.org/posts/999"}, SRC, NOW)
            other.update(keywords=["SIPRI"], matched_keyword_ids=[110], category=["research_media"])
            s.add(other)
            s.save()
            reloaded = PostStore(p)
            self.assertEqual(len(reloaded), 2)
            rec = reloaded.find(feed_only)
            self.assertEqual(len(rec["comments"]), 3)                              # not wiped by feed-only pass
            self.assertEqual(rec["post_text"], BODY)
            self.assertEqual(len(rec["attachments_url"]), 1)
            self.assertTrue(rec["ingested_at"])
            self.assertEqual(reloaded.validate(), [])

    def test_loading_a_file_with_duplicates_merges_them(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "m.json"
            a = parser.build_record(feed_raw(), SRC, NOW)
            b = dict(a)
            p.write_text(json.dumps([a, b]))
            self.assertEqual(len(PostStore(p)), 1)


class DownloaderTests(unittest.TestCase):
    def test_downloads_post_and_comment_media_once(self):
        calls = []

        def fake(url, max_bytes):
            calls.append(url)
            if "video" in url:
                return FetchResult(True, 200, "video/mp4", b"VIDEO-BYTES")
            if "bad" in url:
                return FetchResult(False, 404, None, None, "HTTP 404")
            return FetchResult(True, 200, "image/png" if "c.jpg" not in url else "image/jpeg", b"IMG:" + url.encode()[:20])

        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "downloads"
            rec = parser.build_record(feed_raw(), SRC, NOW)
            rec["comments"] = normalize_comments(comments_raw())
            rec["comments"][0]["media"] = [{"type": "image", "url": "https://x.fbcdn.net/bad.jpg", "thumbnail_url": None,
                                             "alt_text": None, "video_files": None}]
            from extractor.schema import set_post_media
            items = post_media(rec) + [{"type": "video", "url": rec["url"], "caption": None, "thumbnail_url": None,
                                        "alt_text": None, "video_files": {"sd": "https://video.fbcdn.net/v.mp4?tag=sve_sd", "hd": None}}]
            set_post_media(rec, items)
            dl = MediaDownloader(fake, root, {"video_quality": "sd"})
            st = dl.download_for_record(rec)
            self.assertEqual((st["downloaded"], st["failed"]), (4, 1))             # post img+video, 2 comment imgs (c.jpg, gif)
            files = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file() and p.name != "manifest.json")
            self.assertTrue(any(f.startswith("posts/036_SIPRI/pfbid02fUNH6s2yR45/image_01") for f in files), files)
            self.assertTrue(any(f.endswith("video_02.mp4") and f.startswith("posts/") for f in files), files)
            self.assertTrue(any(f.startswith("comments/036_SIPRI/pfbid02fUNH6s2yR45/R1/") for f in files), files)
            n_calls = len(calls)
            st2 = dl.download_for_record(rec)                                      # second run: nothing re-downloaded
            self.assertEqual(st2["downloaded"], 0)
            self.assertEqual(len(calls), n_calls + 1)                              # only the failed one is retried
            manifest = json.loads((root / "manifest.json").read_text())
            self.assertEqual(len(manifest), 5)


class MetricsTests(unittest.TestCase):
    def test_report_with_no_data_has_no_None_text(self):
        from extractor.metrics import format_report
        srcs = [{"id": 21, "name": "ASPI", "duration_sec": 14.6, "scanned": 0, "matched": 0,
                 "comments": 0, "media_downloaded": 0}]
        s = summarize(srcs, [], enabled_keywords=175, run_seconds=15)
        text = "\n".join(format_report(srcs, [], s))
        self.assertNotIn("None", text)

    def test_api_context_is_disposed_not_closed(self):
        from extractor.browser import FacebookBrowser
        calls = []

        class Api:
            def dispose(self): calls.append("dispose")
            def close(self): raise AttributeError("no close")

        class Ctx:
            def close(self): calls.append("ctx")

        fb = FacebookBrowser({})
        fb._api, fb._context = Api(), Ctx()
        fb.__exit__(None, None, None)
        self.assertEqual(calls, ["dispose", "ctx"])

    def test_summary(self):
        ks = KeywordStats()
        ks.add_post(["a", "b"], [1, 2], {"a": "x", "b": "y"}, 10.0)
        ks.add_post(["a"], [1], {"a": "x"}, 4.0)
        kws = ks.as_list()
        self.assertEqual(kws[0]["keyword"], "a")
        self.assertEqual((kws[0]["matched_posts"], kws[0]["seconds_attributed"]), (2, 9.0))
        srcs = [{"duration_sec": 30, "scanned": 10, "matched": 2}, {"duration_sec": 10, "scanned": 10, "matched": 0}]
        s = summarize(srcs, kws, enabled_keywords=10, run_seconds=41)
        self.assertEqual(s["urls"]["avg_seconds_per_url"], 20.0)
        self.assertEqual(s["urls"]["avg_matching_posts_per_url"], 1.0)
        self.assertEqual(s["keywords"]["avg_matching_posts_per_matched_keyword"], 1.5)
        self.assertEqual(s["keywords"]["never_matched"], 8)


if __name__ == "__main__":
    unittest.main()
