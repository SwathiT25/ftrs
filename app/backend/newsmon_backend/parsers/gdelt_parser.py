"""
gdelt_parser.py
================
Parses GDELT's real deployed logs:

  1. trusted_pipeline_YYYY-MM-DD.log — a multi-stage run log with clear
     "===== ... started/finished ====="  block markers and per-stage exit
     codes, produced by run_trusted_pipeline.sh.

  2. gdelt_opensearch_*.checkpoint.json — one JSON file per hourly ingest
     window, tracking processed/indexed article counts for the main daily
     ingestion pipeline.

Note: we intentionally do NOT parse code (the .sh/.py files) to determine
behaviour — the deployed logs are the real source of truth, and (as
confirmed) can drift from the reference code. Parsing is done defensively:
anything unrecognised is kept as raw text rather than dropped.
"""
import ast
import json
import re
from datetime import datetime
from pathlib import Path

RUN_START_RE = re.compile(r"^===== trusted article pipeline started at ([\d\-T:+]+) =====$")
RUN_END_RE = re.compile(
    r"^===== trusted article pipeline finished at ([\d\-T:+]+)\s*"
    r"\(scrape_exit=(-?\d+), publication_exit=(-?\d+),\s*opensearch_exit=(-?\d+)\)\s*=====$"
)
STEP_RE = re.compile(r"^--- (Trusted step \d+): (.*) ---$")
BRACKET_LINE_RE = re.compile(r"^\[([\d\-T:+]+)\] (.*)$")
SCRAPE_FINISHED_RE = re.compile(r"Trusted scrape finished in (\d+)s: (\{.*\})")
INSERTED_RE = re.compile(r"Inserted into raw\.scraped_articles_trusted: (\d+)")
ACTIVE_URLS_RE = re.compile(r"Active trusted URLs not yet scraped: (\d+)")
RECONCILE_RE = re.compile(r"reconciliation scan: scanned=(\d+) missing=(\d+)")
INDEX_STATS_RE = re.compile(
    r"articles=(\d+) embedded=(\d+) indexed=(\d+) truncated=(\d+) skipped=(\d+)"
)
THROUGHPUT_RE = re.compile(r"throughput: ([\d.]+) articles/s")
BLOCKED_RE = re.compile(r"(Trusted )?OpenSearch stage blocked: (.*)")


def _parse_iso(ts: str) -> datetime:
    return datetime.fromisoformat(ts)


def parse_trusted_pipeline_log(path: Path):
    """Returns a list of run dicts, most recent last."""
    if not path.exists():
        return []

    runs = []
    current = None
    current_step = None
    raw_error_lines = []

    with open(path, "r", errors="replace") as f:
        for raw_line in f:
            line = raw_line.rstrip("\n")

            m = RUN_START_RE.match(line)
            if m:
                current = {
                    "started_at": _parse_iso(m.group(1)).isoformat(),
                    "finished_at": None,
                    "scrape_exit": None,
                    "publication_exit": None,
                    "opensearch_exit": None,
                    "active_urls_pending": None,
                    "scrape_duration_s": None,
                    "outcome_counts": {},
                    "failure_breakdown": {},
                    "inserted": None,
                    "reconcile_scanned": None,
                    "reconcile_missing": None,
                    "index_stats": None,
                    "throughput": None,
                    "blocked_reasons": [],
                    "raw_error": None,
                    "steps_seen": [],
                }
                current_step = None
                raw_error_lines = []
                continue

            m = RUN_END_RE.match(line)
            if m and current is not None:
                current["finished_at"] = _parse_iso(m.group(1)).isoformat()
                current["scrape_exit"] = int(m.group(2))
                current["publication_exit"] = int(m.group(3))
                current["opensearch_exit"] = int(m.group(4))
                if raw_error_lines:
                    current["raw_error"] = "\n".join(raw_error_lines)
                runs.append(current)
                current = None
                current_step = None
                continue

            if current is None:
                continue

            m = STEP_RE.match(line)
            if m:
                current_step = m.group(1)
                current["steps_seen"].append(m.group(2))
                continue

            m = BLOCKED_RE.match(line)
            if m:
                current["blocked_reasons"].append(m.group(2))
                continue

            bm = BRACKET_LINE_RE.match(line)
            content = bm.group(2) if bm else line

            m = ACTIVE_URLS_RE.search(content)
            if m:
                current["active_urls_pending"] = int(m.group(1))
                continue

            m = SCRAPE_FINISHED_RE.search(content)
            if m:
                current["scrape_duration_s"] = int(m.group(1))
                try:
                    current["outcome_counts"] = ast.literal_eval(m.group(2))
                except (ValueError, SyntaxError):
                    current["outcome_counts"] = {}
                continue

            m = FAILURE_BREAKDOWN_RE.search(content)
            if m:
                try:
                    current["failure_breakdown"] = ast.literal_eval(m.group(1))
                except (ValueError, SyntaxError):
                    current["failure_breakdown"] = {}
                continue

            m = INSERTED_RE.search(content)
            if m:
                current["inserted"] = int(m.group(1))
                continue

            m = RECONCILE_RE.search(content)
            if m:
                current["reconcile_scanned"] = int(m.group(1))
                current["reconcile_missing"] = int(m.group(2))
                continue

            m = INDEX_STATS_RE.search(content)
            if m:
                current["index_stats"] = {
                    "articles": int(m.group(1)),
                    "embedded": int(m.group(2)),
                    "indexed": int(m.group(3)),
                    "truncated": int(m.group(4)),
                    "skipped": int(m.group(5)),
                }
                continue

            m = THROUGHPUT_RE.search(content)
            if m:
                current["throughput"] = float(m.group(1))
                continue

            # Anything else is only treated as a raw error/traceback line if it
            # actually looks like one — plain progress/info lines (e.g. "Per-URL
            # results logged to ...") must never be mistaken for a failure.
            looks_like_error = bool(re.search(
                r"Traceback|Error[:\s]|Exception|^\s{2,}\S|^\s*File \"", line
            ))
            if looks_like_error:
                raw_error_lines.append(line)

    # Derive a status for each run
    for run in runs:
        exits = [run["scrape_exit"], run["publication_exit"], run["opensearch_exit"]]
        if any(e not in (0, None) for e in exits):
            run["status"] = "FAILED"
            # figure out root-cause stage vs cascade
            if run["scrape_exit"] not in (0, None):
                run["root_cause_stage"] = "Scrape trusted URLs"
            elif run["publication_exit"] not in (0, None):
                run["root_cause_stage"] = "Publication metadata"
            else:
                run["root_cause_stage"] = "OpenSearch indexing"
        else:
            counts = run.get("outcome_counts") or {}
            failed = counts.get("FAILED", 0)
            total = sum(counts.values()) if counts else 0
            if total and failed / total >= 0.25:
                run["status"] = "PARTIAL"
            else:
                run["status"] = "SUCCESS"
            run["root_cause_stage"] = None

    return runs


def parse_checkpoint_files(log_dir: Path):
    """Returns the 3 most recent checkpoint window summaries, newest first.
    Was previously unbounded -- returned every checkpoint file ever found,
    which grows without limit as the real log directory accumulates files
    over days/weeks. The Overview page only ever needs "latest known
    window", not the full history (that belongs on a trends/history view)."""
    windows = []
    if not log_dir.exists():
        return windows
    for path in sorted(log_dir.glob("gdelt_opensearch_*checkpoint*.json")):
        try:
            data = json.loads(path.read_text())
        except (json.JSONDecodeError, OSError):
            continue
        m = re.search(r"gdelt_opensearch_(\d{4}-\d{2}-\d{2})(?:_(\d{4})_to_(\d{4}))?", path.stem)
        window = {
            "file": path.name,
            "date": m.group(1) if m else None,
            "start_time": (m.group(2)[:2] + ":" + m.group(2)[2:]) if m and m.group(2) else None,
            "end_time": (m.group(3)[:2] + ":" + m.group(3)[2:]) if m and m.group(3) else None,
            "processed_articles": data.get("processed_articles"),
            "indexed_articles": data.get("indexed_articles"),
            "skipped_articles": len(data.get("skipped_articles", []) or []),
            "updated_at": data.get("updated_at"),
            "ingest_version": data.get("ingest_version"),
        }
        windows.append(window)

    # Sort by the window's own end time (falls back to updated_at, then
    # filename) so ordering is correct even if files aren't named in
    # perfectly sortable order -- then keep only the latest 3, newest first.
    def sort_key(w):
        return (w["date"] or "", w["end_time"] or "", w["updated_at"] or "", w["file"])

    windows.sort(key=sort_key, reverse=True)
    return windows[:3]


def load_all_gdelt_data(log_dir: Path):
    trusted_runs = parse_trusted_pipeline_log(_latest_trusted_log(log_dir))
    daily_runs = load_all_daily_runs(log_dir)
    checkpoints = parse_checkpoint_files(log_dir)
    result_files = [p.name for p in sorted(log_dir.glob("*.jsonl"))] if log_dir.exists() else []
    return {
        "trusted_scraping": trusted_runs,
        "daily_ingestion": daily_runs,
        "checkpoints": checkpoints,
        "log_dir": str(log_dir),
        "result_files": result_files,
    }


def _latest_trusted_log(log_dir: Path) -> Path:
    candidates = sorted(log_dir.glob("trusted_pipeline_*.log"))
    if candidates:
        return candidates[-1]
    return log_dir / "trusted_pipeline.log"  # will not exist; handled gracefully


# ---------------------------------------------------------------------------
# gdelt_daily_pipeline_*.log parsing
# ---------------------------------------------------------------------------

DAILY_RUN_START_RE = re.compile(r"^===== GDELT daily pipeline started at ([\d\-T:+]+) =====$")
DAILY_RUN_END_RE = re.compile(
    r"^===== GDELT daily pipeline finished at ([\d\-T:+]+)\s+"
    r"\((.*)\)\s*=====$"
)
DAILY_EXIT_FIELD_RE = re.compile(r"(\w+_exit)\s*=\s*(-?\d+)")
DAILY_TARGET_RE = re.compile(r"^Target (.*)$")
DAILY_STEP_RE = re.compile(r"^--- Step (\d+): (.*) ---$")
DAILY_BRACKET_RE = re.compile(r"^\[([\d\-T:+]+)\] (.*)$")

INGEST_TYPE_RE = re.compile(
    r"^(export|mentions|gkg): inserted=([\d,]+), already_processed=([\d,]+), not_published=([\d,]+)$"
)
UNIQUE_URLS_RE = re.compile(r"Unique URLs across events/mentions/gkg for this range: ([\d,]+)")
ALREADY_TO_SCRAPE_RE = re.compile(r"Already in raw\.scraped_articles: ([\d,]+); to scrape: ([\d,]+)")
DAILY_SCRAPE_FINISHED_RE = re.compile(r"Scrape finished in (\d+)s: (\{.*\})")
FAILURE_BREAKDOWN_RE = re.compile(r"Failure breakdown: (\{.*\})")
TOTAL_INSERTED_RE = re.compile(r"Total inserted into raw\.scraped_articles this run: ([\d,]+)")
ROW_COUNT_RE = re.compile(r"raw\.scraped_articles total row count now: ([\d,]+)")
ARGPARSE_ERROR_RE = re.compile(r"^\w+\.py: error: (.*)$")


def _n(s):
    return int(s.replace(",", ""))


def parse_daily_pipeline_log(path: Path):
    """Returns a list of run dicts (most recent last) from a single
    gdelt_daily_pipeline_YYYY-MM-DD.log file, which typically contains
    ~24 hourly run blocks."""
    if not path.exists():
        return []

    runs = []
    current = None
    current_step = None
    error_lines = []
    active_scrape_slot = None

    def blank_run(started_at):
        return {
            "started_at": _parse_iso(started_at).isoformat(),
            "finished_at": None,
            "target_window": None,
            "exits": {},
            "ingestion": {},
            "ingestion_error": None,
            "scraping": None,
            "retry_scraping": None,
            "blocked_reasons": [],
            "embed_error": None,
            "embed_error_type": None,
            "steps_seen": [],
        }

    with open(path, "r", errors="replace") as f:
        for raw_line in f:
            line = raw_line.rstrip("\n")

            m = DAILY_RUN_START_RE.match(line)
            if m:
                current = blank_run(m.group(1))
                current_step = None
                active_scrape_slot = None
                error_lines = []
                continue

            m = DAILY_RUN_END_RE.match(line)
            if m and current is not None:
                current["finished_at"] = _parse_iso(m.group(1)).isoformat()
                current["exits"] = {
                    name: int(value) for name, value in DAILY_EXIT_FIELD_RE.findall(m.group(2))
                }
                if error_lines:
                    current["embed_error"] = "\n".join(error_lines)
                    tb_match = re.search(r"(\w+Error)\b", current["embed_error"])
                    current["embed_error_type"] = tb_match.group(1) if tb_match else None
                runs.append(current)
                current = None
                current_step = None
                active_scrape_slot = None
                continue

            if current is None:
                continue

            m = DAILY_TARGET_RE.match(line)
            if m and current["target_window"] is None:
                current["target_window"] = m.group(1)
                continue

            m = DAILY_STEP_RE.match(line)
            if m:
                current_step = int(m.group(1))
                current["steps_seen"].append(m.group(2))
                error_lines = []
                if current_step == 2:
                    active_scrape_slot = "scraping"
                    current["scraping"] = {
                        "unique_urls": None, "already_in_db": None, "to_scrape": None,
                        "duration_s": None, "outcome_counts": {}, "inserted": None,
                        "row_count_after": None, "failure_breakdown": {},
                    }
                elif current_step == 6:
                    active_scrape_slot = "retry_scraping"
                    current["retry_scraping"] = {
                        "unique_urls": None, "already_in_db": None, "to_scrape": None,
                        "duration_s": None, "outcome_counts": {}, "inserted": None,
                        "row_count_after": None, "failure_breakdown": {},
                    }
                else:
                    active_scrape_slot = None
                continue

            bm = DAILY_BRACKET_RE.match(line)
            content = bm.group(2) if bm else line

            m = ARGPARSE_ERROR_RE.match(content)
            if m:
                if current_step == 1:
                    current["ingestion_error"] = m.group(1)
                elif current_step in (2, 6) and active_scrape_slot:
                    current[active_scrape_slot]["error"] = m.group(1)
                continue

            if content.startswith("OpenSearch stage blocked") or content.startswith("Retry OpenSearch stage blocked"):
                current["blocked_reasons"].append(content)
                continue

            m = INGEST_TYPE_RE.match(content.strip())
            if m:
                current["ingestion"][m.group(1)] = {
                    "inserted": _n(m.group(2)),
                    "already_processed": _n(m.group(3)),
                    "not_published": _n(m.group(4)),
                }
                continue

            if active_scrape_slot:
                slot = current[active_scrape_slot]
                m = UNIQUE_URLS_RE.search(content)
                if m:
                    slot["unique_urls"] = _n(m.group(1))
                    continue
                m = ALREADY_TO_SCRAPE_RE.search(content)
                if m:
                    slot["already_in_db"] = _n(m.group(1))
                    slot["to_scrape"] = _n(m.group(2))
                    continue
                m = DAILY_SCRAPE_FINISHED_RE.search(content)
                if m:
                    slot["duration_s"] = int(m.group(1))
                    if bm:
                        slot["finished_ts"] = bm.group(1)
                    try:
                        slot["outcome_counts"] = ast.literal_eval(m.group(2))
                    except (ValueError, SyntaxError):
                        slot["outcome_counts"] = {}
                    continue
                m = FAILURE_BREAKDOWN_RE.search(content)
                if m:
                    try:
                        slot["failure_breakdown"] = ast.literal_eval(m.group(1))
                    except (ValueError, SyntaxError):
                        slot["failure_breakdown"] = {}
                    continue
                m = TOTAL_INSERTED_RE.search(content)
                if m:
                    slot["inserted"] = _n(m.group(1))
                    continue
                m = ROW_COUNT_RE.search(content)
                if m:
                    slot["row_count_after"] = _n(m.group(1))
                    continue

            # Same defensive rule as the trusted-pipeline parser above: only
            # treat a line as part of a traceback if it actually looks like one.
            looks_like_error = bool(re.search(r"Traceback|Error[:\s]|Exception|^\s{2,}\S|^\s*File \"", line))
            if looks_like_error and current_step in (3, 7, None):
                error_lines.append(line)

    for run in runs:
        exits = run["exits"]
        nonzero = [k for k, v in exits.items() if v not in (0, None)]

        if run.get("retry_scraping") and run["retry_scraping"].get("outcome_counts"):
            run["outcome_counts"] = run["retry_scraping"]["outcome_counts"]
        elif run.get("scraping") and run["scraping"].get("outcome_counts"):
            run["outcome_counts"] = run["scraping"]["outcome_counts"]
        else:
            run["outcome_counts"] = {}

        edge_case = (
            run.get("ingestion_error", "").startswith("--end-time must be after")
            if run.get("ingestion_error") else False
        )
        core_ok = exits.get("ingest_exit") == 0 and exits.get("scrape_exit") == 0

        counts = run["outcome_counts"]
        total_items = sum(counts.values())
        failed_rate = (counts.get("FAILED", 0) / total_items) if total_items else 0

        if edge_case:
            run["status"] = "SKIPPED_NO_WINDOW"
        elif not core_ok:
            run["status"] = "FAILED"
        elif nonzero or failed_rate >= 0.25:
            # Exit code 0 only means the script didn't crash — it says
            # nothing about how many individual URLs failed. A run with a
            # clean exit but a high real failure rate is not a plain
            # success, so it's downgraded here the same way the
            # trusted-pipeline parser already does.
            run["status"] = "PARTIAL"
        else:
            run["status"] = "SUCCESS"
        run["failed_stages"] = nonzero

        first_pass_inserted = (run.get("scraping") or {}).get("inserted") or 0
        retry_inserted = (run.get("retry_scraping") or {}).get("inserted") or 0
        run["total_inserted"] = first_pass_inserted + retry_inserted

        # GDELT->Scraper latency: time from run start (ingestion begins) to
        # when the first scraping pass actually finished. This is the
        # closest real, log-backed proxy for "acquisition delay" the
        # requirements doc asks for — labelled honestly as run-start-to-
        # scrape-complete, not true per-event publish latency (which isn't
        # in these logs).
        run["gdelt_to_scraper_latency_s"] = None
        scrape_ts = (run.get("scraping") or {}).get("finished_ts")
        if scrape_ts:
            try:
                run["gdelt_to_scraper_latency_s"] = (
                    _parse_iso(scrape_ts) - _parse_iso(run["started_at"])
                ).total_seconds()
            except (ValueError, TypeError):
                pass

    return runs


def load_all_daily_runs(log_dir: Path):
    """Parses every gdelt_daily_pipeline_*.log file found (each holds ~24
    hourly runs for that calendar day) and returns them all, oldest first."""
    all_runs = []
    if not log_dir.exists():
        return all_runs
    for path in sorted(log_dir.glob("gdelt_daily_pipeline_*.log")):
        all_runs.extend(parse_daily_pipeline_log(path))
    all_runs.sort(key=lambda r: r["started_at"])
    return all_runs