"""Both pipelines end-to-end with a simulated browser (no Facebook, no Playwright needed)."""
import copy
import json
import tempfile
import time
import unittest
from pathlib import Path
from datetime import datetime, timedelta, timezone

from extractor.classifier import KeywordClassifier
from extractor.downloader import FetchResult
from extractor.pipelines import Pipeline
from tests.test_core import comments_raw, feed_raw, validate
from tests.test_pipelines import FB_JSON
from extractor import embedded


def raw_post(text, pid, author_name, author_href, ts_text=None):
    r = feed_raw(text=text)
    r["postLink"] = f"{author_href}/posts/{pid}"
    r["author"] = {"name": author_name, "href": author_href, "avatar": None, "verified": None}
    r["tsText"] = ts_text
    r["images"] = [{"src": f"https://scontent.fbcdn.net/v/t39/{pid}_n.jpg?oh=1", "alt": "", "w": 500}]
    return r


def page_json(age_hours):
    """Facebook page data whose post was created `age_hours` ago."""
    data = copy.deepcopy(FB_JSON)
    story = data["require"][0][1][0]["__bbox"]["result"]["data"]["node"]["story"]
    story["creation_time"] = int(time.time() - age_hours * 3600)
    story["comments"][0]["created_time"] = int(time.time() - age_hours * 3600 + 600)
    return data


class FakeBrowser:
    def __init__(self, profile_posts=None, search_results=None, age_hours=2):
        self.age_hours = age_hours
        self.profile_posts = profile_posts or []
        self.search_results = search_results or {}
        self.fetched = []
        self.profile_cutoffs = []
        self.search_cutoffs = []

    @staticmethod
    def search_url(kw):
        return "https://www.facebook.com/search/posts/?q=" + kw

    def collect_posts(self, source, cap, debug_dir, **kw):
        posts = self.profile_posts[:cap] if cap else self.profile_posts
        self.profile_cutoffs.append(kw.get("cutoff_utc"))
        return posts, {"warnings": [], "page_title": "t", "login_wall": False, "scrolls": 1,
                       "page_stats": {"followers_count": 1234, "following_count": None},
                       "cutoff_utc": kw.get("cutoff_utc"), "cutoff_ist": kw.get("cutoff_utc")}

    def collect_search(self, kw, window, max_results, debug_dir, now=None, max_scrolls=None, cutoff_utc=None):
        res = self.search_results.get(kw, [])
        cutoff = cutoff_utc or (now - timedelta(hours=window))
        if isinstance(cutoff, str):
            cutoff = datetime.fromisoformat(cutoff.replace("Z", "+00:00"))
        self.search_cutoffs.append(cutoff.astimezone(timezone.utc).isoformat())
        return res, {"login_wall": False, "seen": len(res), "stale": 0, "warnings": [], "scrolls": 1,
                     "cutoff_utc": cutoff.astimezone(timezone.utc).isoformat(),
                     "cutoff_ist": cutoff.astimezone(timezone.utc).isoformat()}

    def collect_post_detail(self, url, debug_dir):
        emb = embedded.mine_post(embedded.objects_from(None, '<script type="application/json">' + json.dumps(page_json(self.age_hours)) + "</script>"))
        return {"raw": None, "comments_raw": comments_raw(), "comments_truncated": False, "reaction_tabs": [],
                "video_urls": [], "video_poster": None, "login_wall": False, "logged_in": True, "warnings": [],
                "embedded": emb}

    def fetch(self, url, max_bytes):
        self.fetched.append(url)
        return FetchResult(True, 200, "image/jpeg", b"IMG" + url.encode()[-12:])


CFG = {"collect_details": True, "collect_comments": True, "delay_between_posts_sec": [0, 0],
       "delay_between_sources_sec": [0, 0], "download_emojis": True, "download_media": True,
       "download_post_media": True, "download_comment_media": True, "download_dir": "downloads",
       "profile": {"max_posts_per_source": 0}, "keyword": {"window_hours": 24, "max_results_per_keyword": 15}}
CLASSIFIER = KeywordClassifier([{"id": 1, "keyword": "navy", "category": "maritime"},
                                {"id": 2, "keyword": "port", "category": "maritime"}])
SIPRI = {"id": 36, "url": "https://www.facebook.com/sipri.org", "name": "SIPRI"}
SIPRI_URL = "https://www.facebook.com/sipri.org"


class EndToEnd(unittest.TestCase):
    def test_profile_pipeline_stores_every_post_with_timestamps(self):
        posts = [raw_post("The navy exercise", "p1", "SIPRI", SIPRI_URL, "3h"),
                 raw_post("Nothing relevant here at all today", "p2", "SIPRI", SIPRI_URL, "4 days ago"),
                 raw_post("Yet another unrelated post about weather", "p3", "SIPRI", SIPRI_URL, "14 July 2026")]
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            pl = Pipeline("profile", CFG, root / "output", root, FakeBrowser(profile_posts=posts), CLASSIFIER, True)
            pl.run_profiles([SIPRI])
            split_path = root / "output" / "profile_posts_by_url" / "36_SIPRI.json"
            recs = json.loads(split_path.read_text())
            self.assertFalse((root / "output" / "profile_posts.json").exists())
            self.assertEqual(len(recs), 3)                                  # ALL posts, not only keyword matches
            self.assertTrue(all(r["timestamp"] for r in recs))              # never null
            self.assertEqual(sum(1 for r in recs if r["keywords"]), 1)
            self.assertTrue(all(r["followers_count"] == 1234 for r in recs))
            self.assertTrue(all(len(r["comments"]) == 3 for r in recs))
            self.assertTrue(all(r["reactions"]["like"] == 5 for r in recs))  # split from page data
            self.assertTrue(any((root / "downloads" / "profile_posts").rglob("image_01.*")))
            log = json.loads((root / "output" / "profile_log.json").read_text())[-1]
            self.assertEqual(list(log)[-1], "summary")
            self.assertEqual(log["sources"][0]["scanned"], 3)
            self.assertIsNotNone(log["summary"]["urls"]["avg_seconds_per_url"])
            for r in recs:
                self.assertEqual(validate(r), [])

    def test_keyword_pipeline_uses_facebook_results_and_merges(self):
        listed_post = raw_post("navy news from a listed profile", "L1", "SIPRI", SIPRI_URL, "1h")
        good = raw_post("Chinese navy at the port today", "K1", "Some Person", "https://www.facebook.com/some.person", "2h")
        unrelated = raw_post("Totally different story", "K2", "Other", "https://www.facebook.com/other.page", "3h")
        results = {"navy": [good, listed_post, unrelated], "port": [good]}
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            browser = FakeBrowser(search_results=results)
            pl = Pipeline("keyword", CFG, root / "output", root, browser, CLASSIFIER, False)
            pl.run_search([{"id": 1, "keyword": "navy"}, {"id": 2, "keyword": "port"}], [SIPRI])
            navy_recs = json.loads((root / "output" / "keyword_posts_by_keyword" / "1_navy.json").read_text())
            port_recs = json.loads((root / "output" / "keyword_posts_by_keyword" / "2_port.json").read_text())
            recs = navy_recs + [r for r in port_recs if r["post_id"] not in {x["post_id"] for x in navy_recs}]
            self.assertEqual(len(recs), 3)                                  # every Facebook result is kept
            rec = next(r for r in recs if r["post_id"] == "K1")
            self.assertEqual(rec["author_name"], "Some Person")
            self.assertEqual(rec["keywords"], ["navy", "port"])             # found by both keywords -> merged, not duplicated
            self.assertEqual(rec["source_url"], "https://www.facebook.com/search/posts/")
            self.assertTrue(rec["timestamp"])
            self.assertEqual(len(rec["comments"]), 3)
            self.assertEqual(validate(rec), [])
            log = json.loads((root / "output" / "keyword_log.json").read_text())[-1]
            self.assertEqual([r["name"] for r in log["sources"]], ["navy", "port"])
            self.assertEqual(log["sources"][0].get("from_listed_profile", 0), 0)
            self.assertNotIn("not_matching", log["sources"][0])
            self.assertEqual({k["keyword"] for k in log["keywords"]}, {"navy", "port"})
            self.assertFalse((root / "downloads").exists())                 # downloads off -> nothing saved
            navy_file = root / "output" / "keyword_posts_by_keyword" / "1_navy.json"
            port_file = root / "output" / "keyword_posts_by_keyword" / "2_port.json"
            self.assertTrue(navy_file.exists())
            self.assertTrue(port_file.exists())
            self.assertEqual({r["post_id"] for r in json.loads(navy_file.read_text())}, {"K1", "K2", "L1"})
            self.assertEqual({r["post_id"] for r in json.loads(port_file.read_text())}, {"K1"})
            self.assertFalse((root / "output" / "keyword_posts.json").exists())

    def test_post_older_than_24h_by_exact_time_is_dropped(self):
        good = raw_post("Chinese navy at the port today", "K9", "Some Person", "https://www.facebook.com/some.person", "23h")
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            browser = FakeBrowser(search_results={"navy": [good]}, age_hours=30)   # page data says 30 h old
            pl = Pipeline("keyword", CFG, root / "output", root, browser, CLASSIFIER, False)
            pl.run_search([{"id": 1, "keyword": "navy"}], [SIPRI])
            self.assertEqual(json.loads((root / "output" / "keyword_posts_by_keyword" / "1_navy.json").read_text()), [])
            log = json.loads((root / "output" / "keyword_log.json").read_text())[-1]
            self.assertEqual(log["sources"][0]["too_old"], 1)

    def test_batch_cutoff_is_reused_for_all_keywords(self):
        results = {"navy": [raw_post("navy", "K1", "A", "https://www.facebook.com/a", "1h")],
                   "port": [raw_post("port", "K2", "B", "https://www.facebook.com/b", "1h")]}
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            browser = FakeBrowser(search_results=results)
            pl = Pipeline("keyword", CFG, root / "output", root, browser, CLASSIFIER, False)
            pl.run_search([{"id": 1, "keyword": "navy"}, {"id": 2, "keyword": "port"}], [SIPRI])
            self.assertEqual(len(browser.search_cutoffs), 2)
            self.assertEqual(browser.search_cutoffs[0], browser.search_cutoffs[1])

    def test_batch_cutoff_is_reused_for_all_profiles(self):
        cfg = copy.deepcopy(CFG)
        cfg["min_published_at"] = "2026-10-05T00:00:00Z"
        sources = [SIPRI, {"id": 37, "url": "https://www.facebook.com/other", "name": "Other"}]
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            browser = FakeBrowser(profile_posts=[raw_post("post", "P1", "A", SIPRI_URL, "1h")])
            pl = Pipeline("profile", cfg, root / "output", root, browser, CLASSIFIER, True)
            pl.run_profiles(sources)
            self.assertEqual(browser.profile_cutoffs[0], browser.profile_cutoffs[1])
            self.assertIn("2026-10-05T00:00:00", browser.profile_cutoffs[0])

    def test_next_keyword_run_reuses_previous_logged_cutoff(self):
        results = {"navy": [raw_post("navy", "K1", "A", "https://www.facebook.com/a", "1h")]}
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            first = FakeBrowser(search_results=results)
            Pipeline("keyword", CFG, root / "output", root, first, CLASSIFIER, False).run_search(
                [{"id": 1, "keyword": "navy"}], [SIPRI])
            second = FakeBrowser(search_results=results)
            Pipeline("keyword", CFG, root / "output", root, second, CLASSIFIER, False).run_search(
                [{"id": 1, "keyword": "navy"}], [SIPRI])
            previous_run = json.loads((root / "output" / "keyword_log.json").read_text())[-2]
            self.assertEqual(second.search_cutoffs[0], previous_run["finished_at"].replace("Z", "+00:00"))


if __name__ == "__main__":
    unittest.main()
