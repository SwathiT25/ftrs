import unittest
from datetime import datetime, timezone
from pathlib import Path

from chirpwire_collector.parser import parse_relative_time, parse_search_html

FIXTURES = Path(__file__).parent / "fixtures"


class RelativeTimeTests(unittest.TestCase):
    def test_minutes(self):
        anchor = datetime(2026, 1, 1, tzinfo=timezone.utc)
        dt, seconds = parse_relative_time("5 minutes ago", anchor)
        self.assertEqual(seconds, 300)
        self.assertEqual(dt.isoformat(), "2025-12-31T23:55:00+00:00")

    def test_days(self):
        anchor = datetime(2026, 1, 10, tzinfo=timezone.utc)
        dt, seconds = parse_relative_time("3 days ago", anchor)
        self.assertEqual(seconds, 3 * 86400)

    def test_just_now(self):
        anchor = datetime(2026, 1, 1, tzinfo=timezone.utc)
        dt, seconds = parse_relative_time("Just now", anchor)
        self.assertEqual(seconds, 0)
        self.assertEqual(dt, anchor)

    def test_unparseable(self):
        dt, seconds = parse_relative_time("sometime long ago", datetime.now(timezone.utc))
        self.assertIsNone(dt)
        self.assertIsNone(seconds)


class ParseSearchHtmlTests(unittest.TestCase):
    def test_parses_expected_fields(self):
        html = (FIXTURES / "search_sample.html").read_text(encoding="utf-8")
        anchor = datetime(2026, 9, 24, 12, 0, tzinfo=timezone.utc)
        posts = parse_search_html(html, fetched_at=anchor)

        self.assertEqual(len(posts), 30)

        first = posts[0]
        self.assertEqual(first.post_id, "2000001")
        self.assertEqual(first.author_handle, "sample_account_1")
        self.assertEqual(first.author_name, "Sample Account 1")
        self.assertEqual(first.relative_time_text, "1 minutes ago")
        self.assertIn("testhashtag", first.hashtags)
        self.assertEqual(first.media, [])

        last = posts[-1]
        self.assertEqual(last.post_id, "2000030")
        self.assertEqual(last.author_handle, "sample_account_30")

    def test_media_kind_is_identified_by_known_class_not_position(self):
        # The media wrapper carries an extra, unrelated class ("lazyload")
        # listed BEFORE the real media class in the HTML. If `kind` were
        # still read from class_list[0] (the bug in finding #6), this would
        # wrongly report "lazyload" instead of "publication-video".
        html = (
            '<div class="post-list-item" data-list-item="9000001">'
            '<div class="post-username">'
            '<a href="https://chirpwire.net/acct_test">'
            '<span class="user-name-holder">'
            '<span class="user-name-holder__name">Test Acct</span>'
            "</span></a></div>"
            '<div class="post-time">5 minutes ago</div>'
            '<div data-post-text="9000001">Body text</div>'
            '<div class="lazyload publication-video">'
            '<a href="https://chirpwire.net/media/video1.mp4"></a>'
            "</div>"
            "</div>"
        )
        posts = parse_search_html(html, fetched_at=datetime(2026, 9, 24, 12, 0, tzinfo=timezone.utc))

        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0].media, [{"url": "https://chirpwire.net/media/video1.mp4", "kind": "publication-video"}])


if __name__ == "__main__":
    unittest.main()
