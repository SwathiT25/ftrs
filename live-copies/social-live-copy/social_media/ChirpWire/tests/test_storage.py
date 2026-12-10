import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from chirpwire_collector import config, storage
from chirpwire_collector.parser import ParsedPost


def make_post(post_id: str) -> ParsedPost:
    return ParsedPost(
        post_id=post_id,
        thread_url=f"https://chirpwire.net/thread/{post_id}",
        author_handle="tester",
        author_name="Tester",
        text="sample",
        hashtags=["sample"],
        media=[],
        relative_time_text="1 minute ago",
        estimated_time_utc=datetime.now(timezone.utc).isoformat(),
        seconds_ago=60,
        raw_html="<div></div>",
    )


class StorageDedupTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._original_output_dir = config.OUTPUT_DIR
        config.OUTPUT_DIR = Path(self._tmp.name)

    def tearDown(self):
        config.OUTPUT_DIR = self._original_output_dir
        self._tmp.cleanup()

    def test_all_hashtags_append_to_one_file(self):
        now = datetime.now(timezone.utc)
        # Same run: one existing_keys set shared across both hashtags, same
        # as run_all() threading one set through every collect_hashtag() call.
        existing_keys = storage.load_existing_keys()
        storage.append_posts("tag_a", [make_post("1")], now, existing_keys)
        storage.append_posts("tag_b", [make_post("2")], now, existing_keys)

        self.assertEqual(storage.output_file().name, "output.jsonl")
        self.assertEqual(len(list(storage.output_file().parent.glob("*.jsonl"))), 1)

    def test_dedup_across_overlapping_runs_for_same_hashtag(self):
        now = datetime.now(timezone.utc)
        # Each call reloads existing_keys from disk, simulating two separate
        # overlapping run_once.py invocations (separate processes), not two
        # hashtags within the same run.
        written_first, duplicates_first = storage.append_posts(
            "sample_tag", [make_post("1"), make_post("2")], now, storage.load_existing_keys()
        )
        self.assertEqual(written_first, 2)
        self.assertEqual(duplicates_first, 0)

        # Simulate a second, overlapping hourly run: post "2" appears again.
        written_second, duplicates_second = storage.append_posts(
            "sample_tag", [make_post("2"), make_post("3")], now, storage.load_existing_keys()
        )
        self.assertEqual(written_second, 1)
        self.assertEqual(duplicates_second, 1)

        self.assertEqual(
            storage.load_existing_keys(),
            {("1", "sample_tag"), ("2", "sample_tag"), ("3", "sample_tag")},
        )

    def test_same_post_under_two_hashtags_gets_a_line_each(self):
        now = datetime.now(timezone.utc)
        existing_keys = storage.load_existing_keys()
        storage.append_posts("tag_a", [make_post("shared_post")], now, existing_keys)
        written, duplicates = storage.append_posts(
            "tag_b", [make_post("shared_post")], now, existing_keys
        )

        self.assertEqual(written, 1)  # new for tag_b, even though post_id repeats
        self.assertEqual(duplicates, 0)  # different hashtag, so not a duplicate from tag_b's view
        self.assertEqual(
            storage.load_existing_keys(),
            {("shared_post", "tag_a"), ("shared_post", "tag_b")},
        )

    def test_has_prior_data_is_per_hashtag(self):
        self.assertFalse(storage.has_prior_data("fresh_tag", storage.load_existing_keys()))
        storage.append_posts(
            "other_tag", [make_post("1")], datetime.now(timezone.utc), storage.load_existing_keys()
        )
        self.assertFalse(
            storage.has_prior_data("fresh_tag", storage.load_existing_keys())
        )  # unrelated tag in the same file
        storage.append_posts(
            "fresh_tag", [make_post("2")], datetime.now(timezone.utc), storage.load_existing_keys()
        )
        self.assertTrue(storage.has_prior_data("fresh_tag", storage.load_existing_keys()))


if __name__ == "__main__":
    unittest.main()
