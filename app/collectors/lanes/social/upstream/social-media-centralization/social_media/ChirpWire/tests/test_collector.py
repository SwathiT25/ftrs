import tempfile
import unittest
from pathlib import Path

from chirpwire_collector import config, storage
from chirpwire_collector.client import ChirpWireError
from chirpwire_collector.collector import collect_hashtag
from chirpwire_collector.config import HashtagConfig

FIXTURES = Path(__file__).parent / "fixtures"


class FakeClient:
    """Serves the same fixtures as run_once.py's --dry-run mode: page 1 has
    a full 30 recent posts (so the pagination logic genuinely calls
    load_more instead of stopping on a short page), page 2 has 3 more
    recent posts followed by one well outside any reasonable lookback
    window.
    """

    def __init__(self):
        self._search_html = (FIXTURES / "search_sample.html").read_text(encoding="utf-8")
        self._load_more_html = (FIXTURES / "load_more_sample.html").read_text(encoding="utf-8")
        self.load_more_calls = 0

    def search(self, query: str):
        return self._search_html

    def load_more(self, query: str, offset: int):
        self.load_more_calls += 1
        if self.load_more_calls > 1:
            return None
        return self._load_more_html


class CollectHashtagTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._original_output_dir = config.OUTPUT_DIR
        config.OUTPUT_DIR = Path(self._tmp.name)

    def tearDown(self):
        config.OUTPUT_DIR = self._original_output_dir
        self._tmp.cleanup()

    def test_stops_pagination_once_a_post_is_older_than_lookback(self):
        client = FakeClient()
        cfg = HashtagConfig(id=1, tag="testhashtag", lookback_hours=24, max_pages=20)

        result = collect_hashtag(client, cfg, set())

        # Page 1: 30 recent posts, all kept (and full page size, so load_more
        # is genuinely called instead of stopping on a short page).
        # Page 2: 4 posts fetched, but the 4th ("10 days ago") is past the
        # lookback+margin cutoff, so only the first 3 are kept and pagination
        # stops without ever attempting a 3rd load_more call.
        self.assertIsNone(result["error"])
        self.assertEqual(result["fetched"], 30 + 4)
        self.assertEqual(result["written"], 30 + 3)
        self.assertEqual(result["pages"], 2)
        self.assertEqual(client.load_more_calls, 1)
        self.assertEqual(result["stop_reason"], "lookback_cutoff")

    def test_overlapping_run_only_writes_new_posts(self):
        client = FakeClient()
        cfg = HashtagConfig(id=1, tag="testhashtag", lookback_hours=24, max_pages=20)

        # Each call reloads existing_keys from disk, simulating two separate
        # overlapping run_once.py invocations (separate processes), matching
        # how run_all() loads the set once per run, not once per call.
        first = collect_hashtag(client, cfg, storage.load_existing_keys())
        self.assertEqual(first["written"], 33)

        client2 = FakeClient()
        second = collect_hashtag(client2, cfg, storage.load_existing_keys())
        self.assertEqual(second["fetched"], 34)
        self.assertEqual(second["written"], 0)  # all already on file
        self.assertEqual(second["duplicates"], 33)  # same 33 kept-in-window posts, now all dupes

    def test_stop_reason_end_of_results_on_short_page(self):
        class ShortPageClient:
            """Page 1 has 2 recent posts, well under PAGE_SIZE (30), and
            there's no old post to trigger a lookback-based stop — the only
            reason pagination should stop here is that the page was short.
            """

            POST_TEMPLATE = (
                '<div class="post-list-item" data-list-item="{id}">'
                '<div class="post-username">'
                '<a href="https://chirpwire.net/acct_{n}">'
                '<span class="user-name-holder">'
                '<span class="user-name-holder__name">Acct {n}</span>'
                "</span></a></div>"
                '<div class="post-time">{n} minutes ago</div>'
                '<div data-post-text="{id}">Body {n}</div>'
                "</div>"
            )

            def __init__(self):
                self.load_more_calls = 0

            def search(self, query: str):
                return "".join(
                    self.POST_TEMPLATE.format(id=3000000 + n, n=n) for n in range(1, 3)
                )

            def load_more(self, query: str, offset: int):
                self.load_more_calls += 1
                return None

        client = ShortPageClient()
        cfg = HashtagConfig(id=2, tag="shorttag", lookback_hours=24, max_pages=20)

        result = collect_hashtag(client, cfg, set())

        self.assertIsNone(result["error"])
        self.assertEqual(result["fetched"], 2)
        self.assertEqual(result["written"], 2)
        self.assertEqual(result["pages"], 1)
        self.assertEqual(result["stop_reason"], "end_of_results")
        self.assertEqual(client.load_more_calls, 0)  # short page stops before a 2nd call

    def test_stop_reason_max_pages_reached(self):
        client = FakeClient()  # page 1 is a full, all-recent 30-post page
        cfg = HashtagConfig(id=3, tag="testhashtag", lookback_hours=24, max_pages=1)

        result = collect_hashtag(client, cfg, set())

        self.assertIsNone(result["error"])
        self.assertEqual(result["pages"], 1)
        self.assertEqual(result["stop_reason"], "max_pages_reached")
        self.assertEqual(client.load_more_calls, 0)  # capped before a 2nd page is fetched

    def test_chirpwire_error_is_caught_and_recorded_not_raised(self):
        class RaisingClient:
            def search(self, query: str):
                raise ChirpWireError("HTTP 403 from /native_api/explore/search")

        cfg = HashtagConfig(id=4, tag="errortag", lookback_hours=24, max_pages=20)

        result = collect_hashtag(RaisingClient(), cfg, set())  # must not raise

        self.assertEqual(result["error"], "HTTP 403 from /native_api/explore/search")
        self.assertEqual(result["stop_reason"], "error")
        self.assertEqual(result["fetched"], 0)
        self.assertEqual(result["written"], 0)

    def test_unexpected_exception_is_caught_and_recorded_not_raised(self):
        class BuggyClient:
            def search(self, query: str):
                raise KeyError("some unanticipated bug, not a ChirpWireError")

        cfg = HashtagConfig(id=5, tag="buggytag", lookback_hours=24, max_pages=20)

        result = collect_hashtag(BuggyClient(), cfg, set())  # must not raise, must not crash the run

        self.assertIsNotNone(result["error"])
        self.assertEqual(result["stop_reason"], "unexpected_error")

    def test_unparseable_time_is_kept_but_logged_once_per_run(self):
        POST_TEMPLATE = (
            '<div class="post-list-item" data-list-item="{id}">'
            '<div class="post-username">'
            '<a href="https://chirpwire.net/acct_{n}">'
            '<span class="user-name-holder">'
            '<span class="user-name-holder__name">Acct {n}</span>'
            "</span></a></div>"
            '<div class="post-time">Yesterday</div>'
            '<div data-post-text="{id}">Body {n}</div>'
            "</div>"
        )

        class UnparseableTimeClient:
            def __init__(self):
                self.load_more_calls = 0

            def search(self, query: str):
                # Two posts, both with a "Yesterday" timestamp that neither
                # RELATIVE_TIME_RE nor JUST_NOW_RE matches - both should be
                # kept (unchanged behavior) but only ONE warning should be
                # logged for the whole run, not one per affected post.
                return "".join(
                    POST_TEMPLATE.format(id=9100000 + n, n=n) for n in range(1, 3)
                )

            def load_more(self, query: str, offset: int):
                self.load_more_calls += 1
                return None

        client = UnparseableTimeClient()
        cfg = HashtagConfig(id=6, tag="unparsabletag", lookback_hours=24, max_pages=20)

        with self.assertLogs("chirpwire.collector", level="WARNING") as log_ctx:
            result = collect_hashtag(client, cfg, set())

        self.assertIsNone(result["error"])
        self.assertEqual(result["fetched"], 2)
        self.assertEqual(result["written"], 2)  # both kept despite unparseable time
        warnings = [r for r in log_ctx.records if r.levelname == "WARNING"]
        self.assertEqual(len(warnings), 1)  # rate-limited to once per run, not once per post
        self.assertIn("unparseable relative-time", warnings[0].getMessage())


if __name__ == "__main__":
    unittest.main()
