"""Parsing and status rules for the database-backed Trusted Source and GDELT readers.
Sample text is copied from real rows in raw.website_scraper_logs / raw.gdelt_pipeline_steps (no DB needed)."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from newsmon_backend import db_source as d  # noqa: E402

FINISHED = """[53209cf0] crawl | ----------------------------------------------------------------------
KEYWORD EFFICACY (0 keywords over 253 sites)
----------------------------------------------------------------------
  (no keyword-scoped matches recorded)
======================================================================
PIPELINE FINISHED
======================================================================
Status              : ABORTED
Duration (seconds)  : 21803
Sites   total/ok/empty/failed : 253 / 176 / 67 / 77
URLs discovered/crawled/matched/failed : 0 / 15750 / 14813 / 205
Rows synced         : 0
Keywords with hits  : 0 / 0
Warnings            : 76
Errors              : 0
Reason              : Manually stopped.
======================================================================"""

SITE_FAILED = ("SITE  bipss.org.bd | status=FAILED adapter=- discovered=0 crawled=93 matched=92 failed=1 | 614s | "
               "[GenericCrawl] bipss.org.bd exceeded 600s per-site budget.")
SITE_OK = "SITE  assamtribune.com | status=SUCCESS adapter=- discovered=0 crawled=12 matched=12 failed=0 | 65s"


def test_finish_block_is_parsed():
    f = d._parse_finish(FINISHED)
    assert f["status"] == "ABORTED" and f["duration"] == 21803
    assert f["sites"] == {"total": 253, "ok": 176, "empty": 67, "failed": 77}
    assert f["urls"]["crawled"] == 15750 and f["warnings"] == 76 and f["errors"] == 0
    assert f["reason"] == "Manually stopped."


def test_no_finish_block():
    assert d._parse_finish("[x] crawl | SITE START a.com") is None
    assert d._parse_finish(None) is None


def test_site_result_lines():
    m = d._RE_SITE_RESULT.match(SITE_FAILED)
    assert m.group("site") == "bipss.org.bd" and m.group("status") == "FAILED" and m.group("dur") == "614"
    assert "per-site budget" in m.group("note")
    kv = dict(d._RE_KV.findall(m.group("kv")))
    assert kv["crawled"] == "93" and kv["failed"] == "1"
    ok = d._RE_SITE_RESULT.match(SITE_OK)
    assert ok.group("status") == "SUCCESS" and ok.group("note") is None


def test_site_reason_tags():
    assert d._site_reason("FAILED", "[GenericCrawl] x exceeded 600s per-site budget.") == "Timed out (600 s budget)"
    assert d._site_reason("FAILED", "1 page(s) failed during crawl.") == "Page failed during crawl"
    assert d._site_reason("EMPTY", "No new article content discovered within recency window.") == "No new content"
    assert d._site_reason("SUCCESS", None) is None


def test_ts_run_status_rules():
    aborted = {"status": "ABORTED"}
    assert d._ts_run_status(aborted, False, 250, 79, 0, covered_all=False) == "INTERRUPTED"
    assert d._ts_run_status(aborted, False, 253, 77, 0, covered_all=True) == "PARTIAL"  # every site was reached
    assert d._ts_run_status(aborted, False, 253, 0, 0, covered_all=True) == "SUCCESS"
    assert d._ts_run_status({"status": "FAILED"}, False, 0, 0, 1) == "FAILED"
    assert d._ts_run_status(None, True, 10, 3, 0) == "RUNNING"
    assert d._ts_run_status(None, False, 100, 55, 0) == "STALLED"
    assert d._ts_run_status(None, False, 0, 0, 2) == "FAILED"
    assert d._ts_run_status({"status": "SUCCESS"}, False, 10, 10, 0) == "FAILED"  # every site failed


def test_gdelt_failure_breakdown_and_scrape():
    step = {"status": "succeeded", "rows_affected": 653, "finished_at": datetime(2026, 11, 24, 11, 41, tzinfo=timezone.utc),
            "metrics": {"unique_urls": 3581, "result_counts": {"DONE": 653, "FAILED": 413, "PENDING": 229, "SKIPPED": 11},
                        "summary_lines": ["[2026-11-24T17:11:19+05:30] Failure breakdown: {'http_error': 195, 'timeout': 14}",
                                          "[2026-11-24T17:11:19+05:30] Scrape finished in 73s: {'FAILED': 413}"]}}
    sc = d._g_scrape(step)
    assert sc["outcome_counts"]["PENDING"] == 229 and sc["duration_s"] == 73
    assert sc["failure_breakdown"] == {"http_error": 195, "timeout": 14}
    assert sc["to_scrape"] == 1306 and sc["already_in_db"] == 3581 - 1306


def test_gdelt_status_and_errors():
    now = datetime.now(timezone.utc)
    assert d._g_status("succeeded", now, now, now) == "done"
    assert d._g_status("failed", now, now, now) == "failed"
    assert d._g_status("running", None, now - timedelta(minutes=5), now) == "running"
    assert d._g_status("running", None, now - timedelta(hours=9), now) == "failed"  # never finished
    steps = [{"step_name": "opensearch_gdelt", "status": "failed", "exit_code": 1,
              "error_summary": "curl: (22) The requested URL returned error: 429\nOpenSearch stage blocked: index bootstrap failed",
              "metrics": {}}]
    raw, kind = d._g_error(steps)
    assert kind == "HTTP 429 from OpenSearch" and "429" in raw
    assert d._g_blocked(steps) == ["OpenSearch stage blocked: index bootstrap failed"]


def _daily(db_status, metadata, steps=()):
    now = datetime.now(timezone.utc)
    r = {"run_id": "r1", "pipeline_name": "gdelt_daily", "trigger_name": "hourly", "status": db_status, "exit_code": 0 if db_status == "succeeded" else 1,
         "started_at": now - timedelta(minutes=5), "finished_at": now, "parent_run_id": None, "metadata": metadata, "target_date": None,
         "window_start": None, "window_end": None}
    return d._gdelt_daily_run(r, list(steps), now)


def test_gdelt_daily_status_rules():
    ok = {"ingest_exit": 0, "scrape_exit": 0, "opensearch_exit": 0}
    assert _daily("succeeded", ok)["status"] == "SUCCESS"
    # ingestion and scraping worked, only OpenSearch failed -> PARTIAL, with the stage named
    run = _daily("failed", {"ingest_exit": 0, "scrape_exit": 0, "opensearch_exit": 1})
    assert run["status"] == "PARTIAL" and run["failed_stages"] == ["opensearch_exit"]
    assert _daily("failed", {"ingest_exit": 1, "scrape_exit": 0})["status"] == "FAILED"


# ----------------------------- analytics builders -----------------------------

def test_ts_site_heatmap_orders_worst_first(monkeypatch):
    t = datetime(2026, 11, 25, tzinfo=timezone.utc)
    calls = {"n": 0}

    def fake_query(sql, params=()):
        calls["n"] += 1
        if calls["n"] == 1:  # newest first, as the SQL returns them
            return [{"run_id": "r2", "started_at": t + timedelta(hours=6)}, {"run_id": "r1", "started_at": t}]
        return [{"run_id": "r1", "site": "a.com", "st": "FAILED"}, {"run_id": "r2", "site": "a.com", "st": "FAILED"},
                {"run_id": "r1", "site": "b.com", "st": "FAILED"}, {"run_id": "r2", "site": "b.com", "st": "SUCCESS"},
                {"run_id": "r1", "site": "c.com", "st": "SUCCESS"}]  # c.com never failed and was not reached in r2

    monkeypatch.setattr(d, "_query", fake_query)
    h = d.ts_site_heatmap(2)
    assert [r["run_id"] for r in h["runs"]] == ["r1", "r2"]  # oldest first
    assert [s["site"] for s in h["sites"]] == ["a.com", "b.com"] and h["sites_total"] == 3 and h["sites_with_failures"] == 2
    assert h["sites"][0]["cells"] == ["FAILED", "FAILED"] and h["sites"][1]["failed"] == 1


def test_ts_failure_reasons_groups_and_labels(monkeypatch):
    rows = [{"st": "FAILED", "note": "[GenericCrawl] x exceeded 600s per-site budget."}] * 3 + [{"st": "EMPTY", "note": "No new article content discovered"}]
    monkeypatch.setattr(d, "_query", lambda sql, params=(): rows)
    out = d.ts_failure_reasons()
    assert out[0] == {"outcome": "FAILED", "reason": "Timed out (600 s budget)", "count": 3} and out[1]["reason"] == "No new content"


def test_gdelt_stage_matrix_marks_failed_stage(monkeypatch):
    t = datetime(2026, 11, 25, 10, tzinfo=timezone.utc)
    runs = [{"run_id": "b", "started_at": t + timedelta(hours=1)}, {"run_id": "a", "started_at": t}]
    steps = {"a": [{"step_name": "scrape_gdelt_urls", "status": "succeeded"}, {"step_name": "opensearch_gdelt", "status": "failed"}],
             "b": [{"step_name": "scrape_gdelt_urls", "status": "succeeded"}]}
    monkeypatch.setattr(d, "_gdelt_fetch", lambda names, days, limit=None: (runs, steps))
    m = d.gdelt_stage_matrix(2)
    by = {s["key"]: s["cells"] for s in m["stages"]}
    assert by["scrape_gdelt_urls"] == ["SUCCEEDED", "SUCCEEDED"]
    assert by["opensearch_gdelt"] == ["FAILED", None]  # oldest run first; run b never reached the stage
