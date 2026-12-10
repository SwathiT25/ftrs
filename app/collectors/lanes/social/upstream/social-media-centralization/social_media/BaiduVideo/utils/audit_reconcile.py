"""Sync baidu_video_pipeline_run from logs/baidu_video_audit.log*  (log = source of truth).

    python -m utils.audit_reconcile        # run once from BaiduVideo/

Optional: set AUDIT_STALE_HOURS (default 2) = how old an unfinished run must be
before it is closed as "failed (interrupted)".
"""
import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

load_dotenv()
PIPELINE = "baidu_video_keyword_scraper"
STALE_HOURS = float(os.environ.get("AUDIT_STALE_HOURS", 2))
LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) \| (\w+) \| \[([0-9a-f-]{36})\] (.*)$")


def _now_utc():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _engine():
    url = os.environ.get("DATABASE_URL")
    if not url:   # adjust these names if your .env differs
        url = "postgresql+psycopg2://{u}:{p}@{h}:{port}/{d}".format(
            u=os.environ["DB_USER"], p=os.environ["DB_PASSWORD"], h=os.environ["DB_HOST"],
            port=os.environ.get("DB_PORT", "5432"), d=os.environ["DB_NAME"])
    return create_engine(url, connect_args={"connect_timeout": 10})


def _utc(ts):
    """Log times are local (IST); DB times are UTC."""
    return datetime.strptime(ts, "%Y-%m-%d %H:%M:%S").astimezone(timezone.utc).replace(tzinfo=None)


def _int(pattern, msg, default=0):
    m = re.search(pattern, msg)
    return int(m.group(1)) if m else default


def parse_logs(log_dir):
    runs = {}
    for f in sorted(Path(log_dir).glob("baidu_video_audit*.log*")):   # monthly files
        with open(f, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                m = LINE.match(line.rstrip("\n"))
                if not m:
                    continue
                ts, level, rid, msg = m.groups()
                r = runs.setdefault(rid, dict(run_id=rid, started=None, finished=None, status=None,
                                              loaded=0, processed=0, collected=0, filtered=0,
                                              inserted=0, retry_stored=0, dups=0, warnings=0,
                                              crawl_err=0, db_err=0, message=None))
                t = _utc(ts)
                if level == "WARNING":
                    r["warnings"] += 1
                if "[EXECUTION]" in msg and "scraper started" in msg:
                    r["started"] = t
                elif "[CONFIG]" in msg:
                    r["loaded"] = _int(r"keywords=(\d+)", msg)
                elif "[CRAWL]" in msg:
                    r["processed"] = _int(r"keywords_done=(\d+)/", msg)
                    r["collected"] = _int(r"found=(\d+)", msg)
                    r["filtered"] = (_int(r"stale\([^)]*\)=(\d+)", msg)
                                     + _int(r"undated_dropped=(\d+)", msg)
                                     + _int(r"no_url=(\d+)", msg))
                    r["crawl_err"] = _int(r"errors=(\d+)", msg)
                elif "[RETRY] stored=" in msg:
                    r["retry_stored"] = _int(r"stored=(\d+)", msg)
                elif "[FILTER]" in msg:
                    r["dups"] = _int(r"AlreadyKnown\+SameTitle=(\d+)", msg)
                    r["inserted"] = _int(r"NewStored=(\d+)", msg)
                    r["db_err"] = _int(r"DBErrors=(\d+)", msg)
                elif "[EXECUTION]" in msg and "completed successfully" in msg:
                    r["finished"], r["status"], r["message"] = t, "success", "Completed successfully"
                elif "[EXECUTION]" in msg and "finished PARTIAL" in msg:
                    r["finished"], r["status"] = t, "partial_success"
                    r["message"] = msg.split("--", 1)[-1].strip()[:1900]
                elif "[EXECUTION]" in msg and "scraper failed" in msg:
                    r["finished"], r["status"] = t, "failed"
                    r["message"] = msg.split("failed:", 1)[-1].strip()[:1900]
    return runs


COLS = """status=:status, finished_at=:finished, duration_seconds=:dur, items_loaded=:loaded,
          items_processed=:processed, rows_collected=:collected, rows_inserted=:inserted,
          duplicates_skipped=:dups, rows_filtered=:filtered, warnings=:warnings, errors=:errors,
          error_summary=CAST(:err_sum AS jsonb), status_message=:message"""


def reconcile(log_dir):
    """Returns (rows_fixed, rows_created)."""
    runs = parse_logs(log_dir)
    now = _now_utc()
    fixed = created = 0
    with _engine().begin() as c:
        for r in runs.values():
            if not r["started"]:
                continue
            if r["status"] is None:                       # no finish line in the log
                if (now - r["started"]).total_seconds() < STALE_HOURS * 3600:
                    continue                              # probably still running
                r["status"], r["finished"] = "failed", r["started"]
                r["message"] = "Interrupted (no finish line in audit log)"
            errors = r["crawl_err"] + r["db_err"] + (1 if r["status"] == "failed" else 0)
            key = (r["message"] or "error")[:200]
            p = dict(run_id=r["run_id"], status=r["status"], finished=r["finished"],
                     dur=int((r["finished"] - r["started"]).total_seconds()),
                     loaded=r["loaded"], processed=r["processed"], collected=r["collected"],
                     inserted=max(r["inserted"], r["retry_stored"]), dups=r["dups"],
                     filtered=r["filtered"], warnings=r["warnings"], errors=errors,
                     err_sum=json.dumps({key: errors}) if errors else None,   # JSON column
                     message=r["message"], started=r["started"], pipeline=PIPELINE)
            row = c.execute(text("SELECT status FROM baidu_video_pipeline_run WHERE run_id=:run_id"), p).first()
            if row is None:
                c.execute(text("""INSERT INTO baidu_video_pipeline_run
                    (run_id, pipeline_name, started_at, item_type, api_limit_hit, created_at,
                     status, finished_at, duration_seconds, items_loaded, items_processed,
                     rows_collected, rows_inserted, duplicates_skipped, rows_filtered,
                     warnings, errors, error_summary, status_message)
                    VALUES (:run_id, :pipeline, :started, 'KEYWORD', false, now() AT TIME ZONE 'UTC',
                     :status, :finished, :dur, :loaded, :processed, :collected, :inserted, :dups,
                     :filtered, :warnings, :errors, CAST(:err_sum AS jsonb), :message)"""), p)
                created += 1
            elif row[0] == "running":                     # only fix stuck rows, never overwrite good ones
                c.execute(text(f"UPDATE baidu_video_pipeline_run SET {COLS} WHERE run_id=:run_id"), p)
                fixed += 1
    return fixed, created


def record_push(stored, failed, total):
    """Add a dashboard row for a manual push_last_run."""
    now = _now_utc()
    with _engine().begin() as c:
        c.execute(text("""INSERT INTO baidu_video_pipeline_run
            (run_id, pipeline_name, started_at, finished_at, duration_seconds, status, item_type,
             items_loaded, items_processed, rows_collected, rows_inserted, duplicates_skipped,
             rows_filtered, api_limit_hit, warnings, errors, status_message, created_at)
            VALUES (:rid, :pipe, :now, :now, 0, :status, 'KEYWORD', :total, :total, :total,
                    :stored, 0, 0, false, 0, :failed, :msg, :now)"""),
            dict(rid=str(uuid.uuid4()), pipe=PIPELINE, now=now, total=total, stored=stored,
                 failed=failed, status="success" if not failed else "partial_success",
                 msg=f"push_last_run: stored={stored} still_failing={failed}"))


if __name__ == "__main__":
    from scraper import settings as S
    print("fixed, created =", reconcile(S.LOG_DIR))