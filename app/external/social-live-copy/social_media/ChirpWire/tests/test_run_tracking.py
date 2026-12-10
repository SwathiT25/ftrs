import logging
import unittest
from datetime import datetime, timedelta, timezone

from chirpwire_collector.logging_setup import RunSummaryHandler
from chirpwire_collector.run_tracking import build_summary


def make_result(fetched=10, written=5, duplicates=5, error=None):
    return {"fetched": fetched, "written": written, "duplicates": duplicates, "error": error}


class BuildSummaryTests(unittest.TestCase):
    def setUp(self):
        self.started_at = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        self.finished_at = self.started_at + timedelta(seconds=90)

    def test_success_when_no_errors(self):
        results = [make_result(), make_result()]
        summary = build_summary(
            run_id="r1", started_at=self.started_at, finished_at=self.finished_at,
            items_loaded=2, results=results, warning_messages=[], error_messages=[],
        )
        self.assertEqual(summary["status"], "success")
        self.assertEqual(summary["items_loaded"], 2)
        self.assertEqual(summary["items_processed"], 2)
        self.assertEqual(summary["rows_collected"], 20)
        self.assertEqual(summary["rows_inserted"], 10)
        self.assertEqual(summary["duplicates_skipped"], 10)
        self.assertEqual(summary["duration_seconds"], 90)

    def test_partial_success_when_some_hashtags_error(self):
        results = [make_result(), make_result(error="boom")]
        summary = build_summary(
            run_id="r2", started_at=self.started_at, finished_at=self.finished_at,
            items_loaded=2, results=results, warning_messages=[], error_messages=[],
        )
        self.assertEqual(summary["status"], "partial_success")

    def test_failed_when_every_hashtag_errors(self):
        results = [make_result(error="boom"), make_result(error="boom")]
        summary = build_summary(
            run_id="r3", started_at=self.started_at, finished_at=self.finished_at,
            items_loaded=2, results=results, warning_messages=[], error_messages=[],
        )
        self.assertEqual(summary["status"], "failed")

    def test_failed_when_nothing_loaded(self):
        summary = build_summary(
            run_id="r4", started_at=self.started_at, finished_at=self.finished_at,
            items_loaded=0, results=[], warning_messages=[], error_messages=[],
        )
        self.assertEqual(summary["status"], "failed")
        self.assertEqual(summary["items_processed"], 0)
        self.assertEqual(summary["rows_collected"], 0)

    def test_warning_and_error_counts_and_payloads_pass_through(self):
        warnings = [{"time": "t", "hashtag": "x", "message": "careful"}]
        errors = [{"time": "t", "hashtag": "y", "message": "broke"}]
        summary = build_summary(
            run_id="r5", started_at=self.started_at, finished_at=self.finished_at,
            items_loaded=1, results=[make_result()], warning_messages=warnings, error_messages=errors,
        )
        self.assertEqual(summary["warnings"], 1)
        self.assertEqual(summary["errors"], 1)
        self.assertEqual(summary["warning_messages"], warnings)
        self.assertEqual(summary["error_messages"], errors)


class RunSummaryHandlerTests(unittest.TestCase):
    def setUp(self):
        self.logger = logging.getLogger("chirpwire.test_run_summary_handler")
        self.logger.setLevel(logging.INFO)
        self.handler = RunSummaryHandler()
        self.logger.addHandler(self.handler)

    def tearDown(self):
        self.logger.removeHandler(self.handler)

    def test_info_is_ignored_warning_and_error_are_captured(self):
        self.logger.info("ignored")
        self.logger.warning("careful about %s", "x", extra={"hashtag": "sometag"})
        self.logger.error("broke on %s", "y", extra={"hashtag": "othertag"})

        self.assertEqual(len(self.handler.warning_messages), 1)
        self.assertEqual(len(self.handler.error_messages), 1)

        warning = self.handler.warning_messages[0]
        self.assertEqual(warning["hashtag"], "sometag")
        self.assertEqual(warning["message"], "careful about x")
        self.assertIn("time", warning)

        error = self.handler.error_messages[0]
        self.assertEqual(error["hashtag"], "othertag")
        self.assertEqual(error["message"], "broke on y")

    def test_hashtag_defaults_to_none_without_extra(self):
        self.logger.warning("no context here")
        self.assertIsNone(self.handler.warning_messages[0]["hashtag"])


if __name__ == "__main__":
    unittest.main()
