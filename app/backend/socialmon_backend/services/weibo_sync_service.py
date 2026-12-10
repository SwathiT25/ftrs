import logging
import os
import time
from collections import OrderedDict
from datetime import datetime

from sqlalchemy import text

from socialmon_backend.database import engine
from socialmon_backend.utils.paths import WEIBO_LOGS
from socialmon_backend.utils.weibo_log_parser import parse_log_lines

log = logging.getLogger(__name__)

PIPELINE_NAME = "weibo"
ITEM_TYPE = "keyword"
VALID_STATUSES = {"success", "partial", "failure"}

# SUMMARY field names are snake_cased from the log's Key=value pairs.
# Several plausible spellings are tried for each column.
KEYS = {
    "loaded": ("items_loaded", "keywords_loaded", "keywords_total", "total_keywords"),
    "processed": ("items_processed", "keywords_processed", "processed"),
    "collected": ("rows_collected", "posts_collected", "collected"),
    "inserted": ("rows_inserted", "posts_inserted", "inserted"),
    "dupes": ("duplicates_skipped", "duplicates", "duplicate_posts"),
    "warnings": ("warnings", "warning_count"),
    "errors": ("errors", "error_count"),
    "duration": ("duration_seconds", "duration"),
}


def _num(details, names, default=None):
    for name in names:
        value = details.get(name)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return int(value)
    return default


def _read_all_events():
    if not WEIBO_LOGS.exists():
        return []

    events = []
    for path in sorted(WEIBO_LOGS.glob("scraper.log*")):
        if not path.is_file():
            continue
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                events.extend(parse_log_lines(f.readlines()))
        except Exception as exc:
            log.warning("Cannot read %s: %s", path, exc)
    return events


def _build_run(run_id, events):
    events.sort(key=lambda e: e["timestamp"])

    summary = next(
        (e for e in reversed(events) if e["category"] == "SUMMARY"), None
    )
    details = summary["details"] if summary else {}

    started = datetime.fromisoformat(events[0]["timestamp"])
    finished = datetime.fromisoformat(
        (summary or events[-1])["timestamp"]
    )

    log_errors = sum(1 for e in events if e["level"] == "ERROR")
    log_warnings = sum(1 for e in events if e["level"] == "WARNING")

    errors = _num(details, KEYS["errors"], log_errors)
    warnings = _num(details, KEYS["warnings"], log_warnings)

    # Status: trust the SUMMARY's own status if it is one of the 3 valid
    # values; otherwise derive it.
    raw_status = str(details.get("status") or "").strip().lower()
    if raw_status in VALID_STATUSES:
        status = raw_status
    elif raw_status.startswith("fail"):
        status = "failure"
    elif summary is None:
        if log_errors == 0:
            return None  # still running / incomplete: don't record yet
        status = "failure"
    else:
        status = "partial" if errors else "success"

    duration = _num(
        details,
        KEYS["duration"],
        int((finished - started).total_seconds()),
    )

    return {
        "run_id": run_id,
        "started": started,
        "finished": finished,
        "duration": duration,
        "status": status,
        "loaded": _num(details, KEYS["loaded"], 0),
        "processed": _num(details, KEYS["processed"], 0),
        "collected": _num(details, KEYS["collected"], 0),
        "inserted": _num(details, KEYS["inserted"], 0),
        "dupes": _num(details, KEYS["dupes"], 0),
        "warnings": warnings,
        "errors": errors,
    }


def sync_runs_from_log():
    grouped = OrderedDict()
    for event in _read_all_events():
        grouped.setdefault(event["run_id"], []).append(event)

    runs = []
    for run_id, events in grouped.items():
        run = _build_run(run_id, events)
        if run:
            runs.append(run)

    result = {"added": 0, "skipped": 0, "errors": []}
    if not runs:
        return result

    with engine.connect() as conn:
        for run in sorted(runs, key=lambda r: r["started"]):
            try:
                with conn.begin_nested():
                    exists = conn.execute(
                        text("""
                            SELECT 1 FROM weibo_pipeline_runs
                            WHERE run_id::text = :run_id
                        """),
                        {"run_id": run["run_id"]},
                    ).first()

                    if exists:
                        result["skipped"] += 1
                        continue

                    conn.execute(
                        text("""
                            INSERT INTO weibo_pipeline_runs
                                (run_id, pipeline_name, item_type,
                                 started_at, finished_at, duration_seconds,
                                 status, items_loaded, items_processed,
                                 rows_collected, rows_inserted,
                                 duplicates_skipped, warnings, errors)
                            VALUES
                                (:run_id, :pipeline, :item_type,
                                 :started, :finished, :duration,
                                 :status, :loaded, :processed,
                                 :collected, :inserted,
                                 :dupes, :warnings, :errors)
                        """),
                        {
                            "run_id": run["run_id"],
                            "pipeline": PIPELINE_NAME,
                            "item_type": ITEM_TYPE,
                            "started": run["started"],
                            "finished": run["finished"],
                            "duration": run["duration"],
                            "status": run["status"],
                            "loaded": run["loaded"],
                            "processed": run["processed"],
                            "collected": run["collected"],
                            "inserted": run["inserted"],
                            "dupes": run["dupes"],
                            "warnings": run["warnings"],
                            "errors": run["errors"],
                        },
                    )
                    result["added"] += 1
            except Exception as exc:
                log.warning("Run %s not synced: %s", run["run_id"], exc)
                result["errors"].append(f'{run["run_id"]}: not synced (see server log)')
        conn.commit()

    return result


_STATUS_FROM_CENTRAL = {"SUCCESS": "success", "PARTIAL": "partial", "FAILED": "failure"}


def sync_runs_from_central():
    """Copy finished Weibo runs from the central scraper_runs table into weibo_pipeline_runs, so
    the Overview / Statistics pages work wherever the scraper runs (no log files needed).
    Weibo's table holds IST wall-clock in its timestamptz columns, hence the +5h30."""
    result = {"added": 0, "skipped": 0, "errors": []}
    with engine.begin() as conn:
        n = conn.execute(text("SELECT count(*) FROM scraper_runs WHERE platform = 'weibo'")).scalar()
        if not n:
            return None
        rows = conn.execute(text("""
            SELECT r.run_id::text AS run_id, r.status, r.started_at, r.finished_at,
                   r.targets_loaded, r.targets_processed, r.items_processed, r.items_saved,
                   r.duplicates, r.errors,
                   (SELECT count(*) FROM platform_log_entries e
                     WHERE e.run_id = r.run_id AND e.level = 'WARNING') AS warnings
            FROM scraper_runs r
            WHERE r.platform = 'weibo' AND r.status IN ('SUCCESS','PARTIAL','FAILED')
              AND r.finished_at IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM weibo_pipeline_runs w WHERE w.run_id = r.run_id::text)
            ORDER BY r.started_at""")).mappings().all()
        for r in rows:
            conn.execute(text("""
                INSERT INTO weibo_pipeline_runs
                    (run_id, pipeline_name, item_type, started_at, finished_at, duration_seconds,
                     status, items_loaded, items_processed, rows_collected, rows_inserted,
                     duplicates_skipped, warnings, errors)
                VALUES (:run_id, :pipeline, :item_type,
                        :started + interval '5 hours 30 minutes', :finished + interval '5 hours 30 minutes',
                        :duration, :status, :loaded, :processed, :collected, :inserted, :dupes, :warnings, :errors)"""),
                {"run_id": r["run_id"], "pipeline": PIPELINE_NAME, "item_type": ITEM_TYPE,
                 "started": r["started_at"], "finished": r["finished_at"],
                 "duration": int((r["finished_at"] - r["started_at"]).total_seconds()),
                 "status": _STATUS_FROM_CENTRAL[r["status"]], "loaded": r["targets_loaded"] or 0,
                 "processed": r["targets_processed"] or 0, "collected": r["items_processed"] or 0,
                 "inserted": r["items_saved"] or 0, "dupes": r["duplicates"] or 0,
                 "warnings": r["warnings"] or 0, "errors": r["errors"] or 0})
            result["added"] += 1
    return result


def sync_all():
    """Keywords live in monitor_targets (nothing to sync); only the run log is synced."""
    result = {}
    try:
        central = sync_runs_from_central()
        # The log-file sync is only the fallback for installs that have no central Weibo runs;
        # running both would record the same run twice under two different ids.
        result["runs"] = central if central is not None else sync_runs_from_log()
    except Exception as exc:
        log.exception("run sync failed: %s", exc)
        result["runs_error"] = "run sync failed (see server log)"
    return result


_last_sync = 0.0


def maybe_sync(min_interval: float = 60.0):
    """Cheap throttled refresh, safe to call on every overview/runs request.

    Off by default: it INSERTs run rows derived from scraper.log into the
    shared weibo_pipeline_runs table as a side effect of a GET. Enable with
    WEIBO_LOG_SYNC=true (or call POST /sync explicitly).
    """
    global _last_sync
    if os.getenv("WEIBO_LOG_SYNC", "false").lower() != "true":
        return
    now = time.monotonic()
    if now - _last_sync < min_interval:
        return
    _last_sync = now
    try:
        sync_runs_from_log()
    except Exception as exc:
        log.warning("maybe_sync failed: %s", exc)