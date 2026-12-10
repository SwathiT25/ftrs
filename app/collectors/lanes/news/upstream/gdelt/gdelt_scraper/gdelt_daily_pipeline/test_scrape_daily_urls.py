import asyncio
import errno
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import scrape_daily_urls


class ScrapeDailyUrlsTests(unittest.TestCase):
    def test_gateway_refusals_keep_their_reason_and_never_close_the_domain(self):
        def refused(reason):
            return SimpleNamespace(status=403, headers={"X-Fortress-Deny": reason} if reason else {})

        capacity = scrape_daily_urls.egress_denied_result(refused("ERR_FC_MAXCONN"))
        policy = scrape_daily_urls.egress_denied_result(refused("ERR_FC_BLOCKLIST"))
        unknown = scrape_daily_urls.egress_denied_result(refused(None))

        self.assertEqual(capacity["error"], "egress_denied: ERR_FC_MAXCONN")
        self.assertTrue(capacity["retryable"])
        self.assertFalse(policy["retryable"])
        self.assertEqual(policy["egress_denied"], "ERR_FC_BLOCKLIST")
        self.assertTrue(unknown["retryable"])
        for result in (capacity, policy, unknown):
            self.assertEqual(result["status"], "FAILED")
            self.assertFalse(scrape_daily_urls.is_domain_breaker_failure(result))

    def test_gateway_site_failure_is_not_a_refusal(self):
        exc = SimpleNamespace(status=503, headers={"X-Squid-Error": "ERR_CONNECT_FAIL 111"})
        result = scrape_daily_urls.egress_denied_result(exc)
        self.assertEqual(result["error"], "site_unreachable_via_gateway: ERR_CONNECT_FAIL")
        self.assertNotIn("egress_denied", result)
        self.assertTrue(result["retryable"])
        self.assertTrue(scrape_daily_urls.is_domain_breaker_failure(result))

    def test_detects_file_limit_errors_wrapped_by_aiohttp(self):
        class WrappedError(Exception):
            def __init__(self, cause):
                super().__init__("connection failed")
                self.os_error = cause

        error = WrappedError(OSError(errno.EMFILE, "Too many open files"))

        self.assertTrue(scrape_daily_urls.is_file_limit_error(error))
        self.assertFalse(scrape_daily_urls.is_file_limit_error(OSError(errno.ECONNRESET, "reset")))

    def test_file_limit_errors_do_not_count_toward_domain_breaker(self):
        result = {
            "status": "FAILED",
            "retryable": True,
            "file_limit_error": True,
        }

        self.assertFalse(scrape_daily_urls.is_domain_breaker_failure(result))
        self.assertTrue(scrape_daily_urls.is_domain_breaker_failure({
            "status": "FAILED",
            "retryable": True,
        }))

    def test_domain_breaker_throttles_without_dropping_queued_urls(self):
        results = []
        failure = {
            "status": "FAILED",
            "http_status": 503,
            "title": None,
            "content": None,
            "error": "HTTP error",
            "retryable": True,
        }
        with (
            patch.object(scrape_daily_urls, "GLOBAL_WORKERS", 1),
            patch.object(scrape_daily_urls, "PER_DOMAIN_START", 2),
            patch.object(scrape_daily_urls, "PER_DOMAIN_MAX", 2),
            patch.object(scrape_daily_urls, "DOMAIN_BREAKER_THRESHOLD", 1),
            patch.object(scrape_daily_urls, "URL_BUFFER_SIZE", 10),
            patch.object(
                scrape_daily_urls, "_fetch_one_async",
                new=AsyncMock(side_effect=lambda *args: dict(failure)),
            ) as fetch,
            patch.object(scrape_daily_urls, "log") as log_message,
        ):
            counts = asyncio.run(scrape_daily_urls._scrape_urls_async(
                iter([
                    "https://news.example/1",
                    "https://news.example/2",
                    "https://news.example/3",
                ]),
                max_retries=0,
                on_result=results.append,
                on_batch_flush=lambda batch: None,
                flush_every=100,
            ))

        self.assertEqual(counts["FAILED"], 3)
        self.assertEqual(fetch.await_count, 3)
        self.assertEqual(
            {result["url"] for result in results},
            {
                "https://news.example/1",
                "https://news.example/2",
                "https://news.example/3",
            },
        )
        self.assertTrue(any(
            "queued URLs will still be attempted" in call.args[0]
            for call in log_message.call_args_list
        ))

    def test_thin_precision_extraction_retries_with_recall(self):
        precision = SimpleNamespace(text="short extract", title="Precision")
        recall_text = "Recovered article text. " * 20
        recall = SimpleNamespace(text=recall_text, title="Recall")
        with (
            patch.object(scrape_daily_urls, "extract_publication", return_value={}),
            patch.object(
                scrape_daily_urls.trafilatura,
                "bare_extraction",
                side_effect=[precision, recall],
            ) as extract,
        ):
            result = scrape_daily_urls._parse_html("<html></html>", "https://news.example/article")

        self.assertEqual(result["status"], "DONE")
        self.assertEqual(result["content"], recall_text)
        self.assertEqual(result["title"], "Recall")
        self.assertEqual(extract.call_count, 2)
        self.assertTrue(extract.call_args_list[1].kwargs["favor_recall"])


if __name__ == "__main__":
    unittest.main()
