"""Plain-language layer for the Run Tracker UI.

Everything here is a pure function (no I/O), so it can be unit-tested on fixtures built from real rows.
It turns the many technical statuses into a small vocabulary:

  pipeline state : WORKING, RUNNING, ATTENTION, DOWN, NOT_REPORTING
  run result     : COMPLETE, COMPLETE_WITH_ISSUES, STOPPED_EARLY, FAILED, RUNNING
"""
from __future__ import annotations

from .error_translations import translate

STATE_LABELS = {"WORKING": "Working", "RUNNING": "Running now", "ATTENTION": "Needs attention", "DOWN": "Down", "NOT_REPORTING": "Not reporting"}
RESULT_LABELS = {"COMPLETE": "Complete", "COMPLETE_WITH_ISSUES": "Complete with issues", "STOPPED_EARLY": "Stopped early", "FAILED": "Failed", "RUNNING": "Running"}

# the old statuses -> the new pipeline state
_STATE = {"HEALTHY": "WORKING", "HEALTHY_PARTIAL": "WORKING", "RUNNING": "RUNNING", "WARNING": "ATTENTION", "CRITICAL": "DOWN",
          "STOPPED": "DOWN", "NOT_REPORTING": "NOT_REPORTING", "NOT_INTEGRATED": "NOT_REPORTING"}
# the old run statuses -> the new run result
_RESULT = {"SUCCESS": "COMPLETE", "PARTIAL": "COMPLETE_WITH_ISSUES", "FAILED": "FAILED", "RUNNING": "RUNNING",
           "INTERRUPTED": "STOPPED_EARLY", "STALLED": "STOPPED_EARLY", "SKIPPED_NO_WINDOW": "COMPLETE", "UNKNOWN": "FAILED"}
_STATE_RANK = {"DOWN": 4, "NOT_REPORTING": 3, "ATTENTION": 2, "RUNNING": 1, "WORKING": 0}
_RESULT_RANK = {"FAILED": 4, "STOPPED_EARLY": 3, "COMPLETE_WITH_ISSUES": 2, "RUNNING": 1, "COMPLETE": 0}

# GDELT stages shown in the tracker, and the database steps behind each one
GDELT_STAGES = [
    ("download", "Download", ("gdelt_download_load",)),
    ("scrape", "Scrape articles", ("scrape_gdelt_urls",)),
    ("store", "Store", ("publication_metadata_inline",)),
    ("index", "Index for search", ("opensearch_gdelt",)),
    ("retry", "Retry what failed", ("retry_scrape_gdelt", "retry_opensearch_gdelt")),
]


def pipeline_state(old_status: str | None) -> str:
    return _STATE.get(str(old_status or ""), "NOT_REPORTING")


def worst_state(states: list[str]) -> str:
    return max(states, key=lambda s: _STATE_RANK.get(s, 0)) if states else "NOT_REPORTING"


def worst_result(results: list[str]) -> str:
    return max(results, key=lambda r: _RESULT_RANK.get(r, 0)) if results else "COMPLETE"


def result_label(code: str, failed_step: str | None = None) -> str:
    if code == "FAILED" and failed_step:
        return f"Failed at {failed_step.lower()}"
    return RESULT_LABELS.get(code, code.title())


def run_result(old_status: str | None) -> str:
    """Result of a Trusted Source or SATP run (GDELT has its own rules below)."""
    return _RESULT.get(str(old_status or ""), "FAILED")


def _bad(code) -> bool:
    return code not in (0, None)


def gdelt_result(run: dict) -> tuple[str, str | None]:
    """(result code, failed step name or None) for a GDELT daily or trusted-article run.

    A required step counts as failed only if it is still failed after its retry; a first-try failure that the
    retry fixed is "complete with issues"."""
    status = run.get("status")
    if status == "RUNNING":
        return "RUNNING", None
    if status == "SKIPPED_NO_WINDOW":
        return "COMPLETE", None
    ex = {k: v for k, v in (run.get("exits") or {}).items() if not k.startswith("trusted")}      # judged under Trusted Source
    if "ingest_exit" in ex or "scrape_exit" in ex and "retry_scrape_exit" in ex:  # daily pipeline
        if _bad(ex.get("ingest_exit")):
            return "FAILED", "Download"
        if _bad(ex.get("scrape_exit")) and (_bad(ex.get("retry_scrape_exit")) or "retry_scrape_exit" not in ex):
            return "FAILED", "Scrape"
        if _bad(ex.get("publication_exit")):
            return "FAILED", "Store"
        if (_bad(ex.get("opensearch_exit")) or _bad(ex.get("index_bootstrap_exit"))) and (_bad(ex.get("retry_opensearch_exit")) or "retry_opensearch_exit" not in ex):
            return "FAILED", "Index"
        if any(_bad(v) for v in ex.values()) or status == "PARTIAL":
            return "COMPLETE_WITH_ISSUES", None
        return "COMPLETE", None
    # trusted-article run
    if _bad(run.get("scrape_exit")):
        return "FAILED", "Scrape"
    if _bad(run.get("publication_exit")):
        return "FAILED", "Store"
    if _bad(run.get("opensearch_exit")) or status == "FAILED":
        return "FAILED", "Index"
    return ("COMPLETE_WITH_ISSUES", None) if status == "PARTIAL" else ("COMPLETE", None)


STAGE_NAMES = {"gdelt_download_load": "Download and load GDELT files", "scrape_gdelt_urls": "Scrape article URLs", "publication_metadata_inline": "Publication metadata",
               "opensearch_gdelt": "Index for search", "retry_scrape_gdelt": "Retry scrape", "retry_opensearch_gdelt": "Retry indexing", "log_archive": "Archive logs",
               "trusted_subpipeline": "Trusted articles", "trusted_scrape": "Scrape trusted URLs", "trusted_opensearch": "Index trusted articles",
               "ingest_exit": "Download and load", "scrape_exit": "Scrape", "publication_exit": "Publication metadata", "opensearch_exit": "Index for search",
               "retry_scrape_exit": "Retry scrape", "retry_opensearch_exit": "Retry indexing", "index_bootstrap_exit": "Index setup"}


def stage_name(key: str) -> str:
    """A plain name for a GDELT step or exit-code key."""
    return STAGE_NAMES.get(key) or (key.replace("_exit", "").replace("_", " ").capitalize() if not key.startswith("gdelt_window_") else "Hourly window")


def final_outcomes(first: dict | None, retry: dict | None = None) -> dict:
    """The final URL result of a GDELT run once its retry pass is counted.

    The retry pass re-tries only what the first pass left (failed or still pending), so every URL it finishes is a
    success: success = first-pass DONE + retry DONE. What is still failed or pending afterwards is the retry
    pass's own FAILED / PENDING. URLs the first pass skipped are reported again, unchanged, by the retry pass: they stay skipped (counted once).
    Without a retry pass this is just the first pass. One place for this rule, so every screen shows the same numbers.
    """
    first, retry = first or {}, retry or {}
    if retry:
        done = first.get("DONE", 0) + retry.get("DONE", 0)
        failed = retry.get("FAILED", 0)
        # The retry pass re-reports the same skipped URLs (checked on live runs: 14 = 14, 20 = 20, 80 = 80), so adding the two counted
        # every skipped URL twice. Its own figure is the final one; fall back to the first pass if it reports none.
        skipped = retry["SKIPPED"] if "SKIPPED" in retry else first.get("SKIPPED", 0)
        pending = retry.get("PENDING", 0) + sum(v for k, v in retry.items() if k not in ("DONE", "FAILED", "SKIPPED", "PENDING"))
    else:
        done, failed, skipped = first.get("DONE", 0), first.get("FAILED", 0), first.get("SKIPPED", 0)
        pending = first.get("PENDING", 0) + sum(v for k, v in first.items() if k not in ("DONE", "FAILED", "SKIPPED", "PENDING"))
    total = done + failed + skipped + pending
    return {"done": done, "failed": failed, "skipped": skipped, "pending": pending, "total": total,
            "recovered_by_retry": retry.get("DONE", 0),
            "success_rate": round(done / total * 100, 1) if total else None, "failure_rate": round(failed / total * 100, 1) if total else None}


def gdelt_breakdown(run: dict) -> dict | None:
    """Succeeded / skipped / failed / remaining URL split of one GDELT run (final result after the retry pass)."""
    first = (run.get("scraping") or {}).get("outcome_counts") or {}
    retry = (run.get("retry_scraping") or {}).get("outcome_counts") or {}
    if not first and not retry:
        first = run.get("outcome_counts") or {}  # trusted-article runs
    f = final_outcomes(first, retry)
    if not f["total"]:
        return None
    return {"unit": "URLs", "labels": {"remaining": "No usable text"}, "success": f["done"], "empty": f["skipped"], "empty_label": "Skipped", "failed": f["failed"],
            "in_progress": 0, "remaining": f["pending"], "total": f["total"]}


def ts_breakdown(run: dict) -> dict:
    return {"unit": "websites", "labels": {"success": "Got articles", "empty": "No new articles", "remaining": "Not reached"},
            "success": run.get("sites_success", 0), "empty": run.get("sites_empty", 0), "empty_label": "Nothing new",
            "failed": run.get("sites_failed", 0), "in_progress": run.get("sites_in_progress", 0), "remaining": run.get("sites_remaining") or 0,
            "total": run.get("expected_sites") or run.get("sites_total") or 0}


def plain_error(raw: str | None) -> str | None:
    """One plain sentence for a raw error; None if there is no error text."""
    if not raw:
        return None
    first = next((ln for ln in str(raw).splitlines() if ln.strip()), "")
    return translate(first) if first else None


# ------------------------------- sentences ---------------------------------

def _n(v) -> str:
    return f"{int(v):,}"


def ts_sentence(state: str, last: dict | None, chronic: int = 0) -> str:
    if not last:
        return "No Trusted Source crawl has been recorded yet."
    b = ts_breakdown(last)
    res = last.get("result")
    tail = f" {chronic} websites failed in at least 3 of the last 5 crawls." if chronic else ""
    if res == "RUNNING":
        return (f"Crawling websites now: {_n(last['sites_total'])} of {_n(b['total'])} done "
                f"({_n(b['success'])} saved, {_n(b['empty'])} had nothing new, {_n(b['failed'])} failed); {_n(b['remaining'] + b['in_progress'])} still to go.{tail}")
    if res == "STOPPED_EARLY":
        return (f"The last crawl was stopped before it finished: it reached {_n(last['sites_total'])} of {_n(b['total'])} websites "
                f"({_n(b['failed'])} failed).{tail}")
    if res == "FAILED":
        return f"The last crawl failed. {last.get('stop_reason') or last.get('status_message') or ''}".strip() + tail
    if res == "COMPLETE_WITH_ISSUES":
        return f"The last crawl went through all {_n(b['total'])} websites: {_n(b['success'])} saved, {_n(b['empty'])} had nothing new, {_n(b['failed'])} failed.{tail}"
    return f"The last crawl went through all {_n(b['total'])} websites without problems."


def gdelt_sentence(state: str, last_daily: dict | None, failed_step: str | None, reason: str | None, windows_behind: int | None, scheduler_stuck: bool) -> str:
    if not last_daily:
        return "No GDELT run has been recorded yet."
    b = gdelt_breakdown(last_daily) or {}
    parts = []
    if failed_step:
        parts.append(f"Stopped at the “{failed_step.lower()}” step.")
        if reason:
            parts.append(reason)
    elif b:
        parts.append(f"The last hourly run scraped {_n(b['success'])} URLs; {_n(b['remaining'])} had no usable text.")
    else:
        parts.append("The last hourly run completed.")
    if scheduler_stuck and windows_behind:
        parts.append(f"{windows_behind} hourly batches of GDELT data are waiting behind the failing one.")
    return " ".join(parts)


def satp_sentence(runs_today: int, total: int, rows_new: int, problems: int) -> str:
    if problems:
        return f"{problems} of {total} SATP pipelines had a problem in their last run."
    return f"All {total} SATP pipelines completed their last run and stored {_n(rows_new)} new item{'s' if rows_new != 1 else ''}."


def data_sentence(name: str, today: int | None, typical: int | None, last_age_text: str | None) -> str | None:
    if today is None:
        return None
    base = f"{_n(today)} new {name} today"
    if typical:
        base += f" (a normal day is about {_n(typical)})"
    return base + (f"; last one stored {last_age_text}" if last_age_text else "")
