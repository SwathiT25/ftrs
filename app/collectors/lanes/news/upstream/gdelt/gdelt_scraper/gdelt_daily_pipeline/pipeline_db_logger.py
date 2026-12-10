#!/usr/bin/env python3
"""Fail-open structured run logging for the GDELT automation.

Each event is first appended to a local JSONL spool. PostgreSQL writes are
idempotent and best-effort; if the DB is unavailable, the pipeline continues
and a later event/run retries the queued records.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import socket
import sys
import uuid
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import psycopg
from psycopg.types.json import Jsonb


IST = ZoneInfo("Asia/Kolkata")
DEFAULT_DB_HOST = "10.10.180.241"
DEFAULT_DB_PORT = 13355
DEFAULT_DB_NAME = "shaktidb_news"
DEFAULT_DB_USER = "REDACTED"
ERROR_LINE_RE = re.compile(r"\b(error|failed|failure|traceback|exception|warning)\b", re.I)
SUMMARY_LINE_RE = re.compile(
    r"\b(summary|inserted|scrape finished|processed;|failure breakdown|indexed|retry|failed)\b",
    re.I,
)
URI_CREDENTIALS_RE = re.compile(r"(://)[^/@\s:]+:[^/@\s]+@")
SECRET_ASSIGNMENT_RE = re.compile(
    r"(?i)\b(password|passwd|token|api[_-]?key|secret)\s*[:=]\s*\S+"
)
SECRET_QUERY_RE = re.compile(
    r"(?i)([?&](?:password|passwd|token|api[_-]?key|secret|access_key)=)[^&\s]+"
)


DDL_STATEMENTS = (
    "CREATE SCHEMA IF NOT EXISTS raw",
    """
    CREATE TABLE IF NOT EXISTS raw.gdelt_pipeline_runs (
    run_id UUID PRIMARY KEY,
    pipeline_name TEXT NOT NULL,
    trigger_name TEXT,
    run_date DATE,
    target_date DATE,
    window_start TIMESTAMPTZ,
    window_end TIMESTAMPTZ,
    started_at TIMESTAMPTZ NOT NULL,
    finished_at TIMESTAMPTZ,
    status TEXT NOT NULL DEFAULT 'running'
        CHECK (status IN ('running', 'succeeded', 'failed')),
    exit_code INTEGER,
    host_name TEXT,
    parent_run_id UUID,
    log_file TEXT,
    log_archive_status TEXT,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
)
    """,
    "CREATE INDEX IF NOT EXISTS gdelt_pipeline_runs_started_at_idx ON raw.gdelt_pipeline_runs (started_at DESC)",
    "CREATE INDEX IF NOT EXISTS gdelt_pipeline_runs_target_date_idx ON raw.gdelt_pipeline_runs (target_date, pipeline_name)",
    "CREATE INDEX IF NOT EXISTS gdelt_pipeline_runs_status_idx ON raw.gdelt_pipeline_runs (status, started_at DESC)",
    """
    CREATE TABLE IF NOT EXISTS raw.gdelt_pipeline_steps (
    run_id UUID NOT NULL,
    step_name TEXT NOT NULL,
    attempt INTEGER NOT NULL DEFAULT 1 CHECK (attempt > 0),
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    status TEXT NOT NULL DEFAULT 'running'
        CHECK (status IN ('running', 'succeeded', 'failed', 'skipped')),
    exit_code INTEGER,
    retry_pass BOOLEAN NOT NULL DEFAULT FALSE,
    rows_affected BIGINT,
    metrics JSONB NOT NULL DEFAULT '{}'::jsonb,
    error_summary TEXT,
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    PRIMARY KEY (run_id, step_name, attempt)
)
    """,
    "CREATE INDEX IF NOT EXISTS gdelt_pipeline_steps_status_idx ON raw.gdelt_pipeline_steps (status, started_at DESC)",
)


def now_ist() -> datetime:
    return datetime.now(IST)


def iso_ist() -> str:
    return now_ist().isoformat(timespec="seconds")


def make_connection() -> psycopg.Connection:
    timeout = max(1, int(os.environ.get("PIPELINE_LOG_DB_CONNECT_TIMEOUT_S", "1")))
    kwargs: dict[str, Any] = {
        "host": os.environ.get("PGHOST", DEFAULT_DB_HOST),
        "port": int(os.environ.get("PGPORT", str(DEFAULT_DB_PORT))),
        "dbname": os.environ.get("PGDATABASE", DEFAULT_DB_NAME),
        "user": os.environ.get("PGUSER", DEFAULT_DB_USER),
        "connect_timeout": timeout,
        "application_name": "gdelt_pipeline_db_logger",
    }
    password = os.environ.get("PGPASSWORD")
    if password:
        kwargs["password"] = password
    conn = psycopg.connect(**kwargs)
    with conn.cursor() as cur:
        cur.execute("SET TIME ZONE 'Asia/Kolkata'")
        cur.execute("SET lock_timeout = '1000ms'")
        cur.execute("SET statement_timeout = '3000ms'")
    return conn


def json_details(items: list[str]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for item in items:
        key, separator, value = item.partition("=")
        if not separator or not key:
            continue
        try:
            result[key] = json.loads(value)
        except json.JSONDecodeError:
            result[key] = value
    return result


def parse_instant(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=IST)
    return parsed.astimezone(IST)


def append_event(spool_dir: Path, run_id: str, event: dict[str, Any]) -> Path:
    spool_dir.mkdir(parents=True, exist_ok=True)
    path = spool_dir / f"{run_id}.jsonl"
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    return path


def redact(text: str) -> str:
    text = URI_CREDENTIALS_RE.sub(r"\1[redacted]@", text)
    text = SECRET_ASSIGNMENT_RE.sub(lambda match: match.group(1) + "=[redacted]", text)
    return SECRET_QUERY_RE.sub(lambda match: match.group(1) + "[redacted]", text)


def collect_step_metrics(log_file: str | None, offset: int | None) -> tuple[int | None, dict[str, Any], str | None]:
    if not log_file or offset is None:
        return None, {}, None
    path = Path(log_file)
    try:
        with path.open("rb") as stream:
            stream.seek(max(0, offset))
            segment = stream.read().decode("utf-8", errors="replace")
    except OSError:
        return None, {}, None

    return collect_step_metrics_from_text(segment)


def collect_step_metrics_from_text(segment: str) -> tuple[int | None, dict[str, Any], str | None]:
    rows_affected: int | None = None
    per_type_inserted: dict[str, int] = {}
    url_counts: dict[str, int] = {}
    operation_counts: dict[str, int] = {}
    result_counts: dict[str, int] = {}
    progress_summaries: list[str] = []
    errors: list[str] = []

    for raw_line in segment.splitlines():
        line = raw_line.strip()
        if SUMMARY_LINE_RE.search(line):
            progress_summaries.append(redact(line[:700]))
        if ERROR_LINE_RE.search(line):
            errors.append(redact(line[:500]))

        total_match = re.search(
            r"(?:Total inserted into .*? this run|Inserted into raw\.[\w]+)\s*:\s*([\d,]+)",
            line,
            re.I,
        )
        if total_match:
            rows_affected = int(total_match.group(1).replace(",", ""))

        gdelt_match = re.search(
            r"\b(export|mentions|gkg):\s*inserted=([\d,]+)", line, re.I
        )
        if gdelt_match:
            per_type_inserted[gdelt_match.group(1).lower()] = int(
                gdelt_match.group(2).replace(",", "")
            )

        index_match = re.search(
            r"\barticles=([\d,]+)\s+embedded=([\d,]+)\s+indexed=([\d,]+)",
            line,
            re.I,
        )
        if index_match:
            operation_counts = {
                "articles": int(index_match.group(1).replace(",", "")),
                "embedded": int(index_match.group(2).replace(",", "")),
                "indexed": int(index_match.group(3).replace(",", "")),
            }
            rows_affected = operation_counts["indexed"]

        counts_match = re.search(r"(?:scrape finished[^:]*|failure breakdown):\s*(\{.*\})", line, re.I)
        if counts_match:
            try:
                parsed_counts = ast.literal_eval(counts_match.group(1))
                if isinstance(parsed_counts, dict):
                    result_counts = {
                        str(key): value
                        for key, value in parsed_counts.items()
                        if isinstance(value, (int, float, str, bool)) or value is None
                    }
            except (ValueError, SyntaxError):
                pass

        for label, pattern in (
            ("unique_urls", r"Unique URLs .*?:\s*([\d,]+)"),
            ("pending_urls", r"pending to scrape:\s*([\d,]+)"),
        ):
            match = re.search(pattern, line, re.I)
            if match:
                url_counts[label] = int(match.group(1).replace(",", ""))

    if rows_affected is None and per_type_inserted:
        rows_affected = sum(per_type_inserted.values())

    metrics: dict[str, Any] = {}
    if rows_affected is not None:
        metrics["rows_affected"] = rows_affected
    if per_type_inserted:
        metrics["inserted_by_gdelt_type"] = per_type_inserted
    if operation_counts:
        metrics.update(operation_counts)
    if result_counts:
        metrics["result_counts"] = result_counts
    if url_counts:
        metrics.update(url_counts)
    if progress_summaries:
        metrics["summary_lines"] = progress_summaries[-20:]

    error_summary = "\n".join(errors[-8:])[:3500] if errors else None
    return rows_affected, metrics, error_summary


def apply_event(cur: psycopg.Cursor, event: dict[str, Any]) -> None:
    event_type = event["event_type"]
    run_id = uuid.UUID(event["run_id"])

    if event_type == "run_started":
        cur.execute(
            """
            INSERT INTO raw.gdelt_pipeline_runs (
                run_id, pipeline_name, trigger_name, run_date, target_date,
                window_start, window_end, started_at, status, host_name,
                parent_run_id, log_file, metadata
            ) VALUES (
                %s, %s, %s, %s, %s, %s, %s, %s, 'running', %s, %s, %s, %s
            )
            ON CONFLICT (run_id) DO UPDATE SET
                pipeline_name = EXCLUDED.pipeline_name,
                trigger_name = COALESCE(EXCLUDED.trigger_name, raw.gdelt_pipeline_runs.trigger_name),
                run_date = COALESCE(EXCLUDED.run_date, raw.gdelt_pipeline_runs.run_date),
                target_date = COALESCE(EXCLUDED.target_date, raw.gdelt_pipeline_runs.target_date),
                window_start = COALESCE(EXCLUDED.window_start, raw.gdelt_pipeline_runs.window_start),
                window_end = COALESCE(EXCLUDED.window_end, raw.gdelt_pipeline_runs.window_end),
                started_at = LEAST(raw.gdelt_pipeline_runs.started_at, EXCLUDED.started_at),
                host_name = COALESCE(EXCLUDED.host_name, raw.gdelt_pipeline_runs.host_name),
                parent_run_id = COALESCE(EXCLUDED.parent_run_id, raw.gdelt_pipeline_runs.parent_run_id),
                log_file = COALESCE(EXCLUDED.log_file, raw.gdelt_pipeline_runs.log_file),
                metadata = raw.gdelt_pipeline_runs.metadata || EXCLUDED.metadata,
                updated_at = now()
            """,
            (
                run_id,
                event["pipeline_name"],
                event.get("trigger_name"),
                date.fromisoformat(event["run_date"]) if event.get("run_date") else None,
                date.fromisoformat(event["target_date"]) if event.get("target_date") else None,
                parse_instant(event.get("window_start")),
                parse_instant(event.get("window_end")),
                parse_instant(event["occurred_at"]),
                socket.gethostname(),
                uuid.UUID(event["parent_run_id"]) if event.get("parent_run_id") else None,
                event.get("log_file"),
                Jsonb(event.get("metadata") or {}),
            ),
        )
        return

    if event_type == "step_started":
        cur.execute(
            """
            INSERT INTO raw.gdelt_pipeline_steps (
                run_id, step_name, attempt, started_at, status, retry_pass, details
            ) VALUES (%s, %s, %s, %s, 'running', %s, %s)
            ON CONFLICT (run_id, step_name, attempt) DO UPDATE SET
                started_at = COALESCE(
                    LEAST(raw.gdelt_pipeline_steps.started_at, EXCLUDED.started_at),
                    EXCLUDED.started_at
                ),
                status = CASE
                    WHEN raw.gdelt_pipeline_steps.finished_at IS NULL THEN 'running'
                    ELSE raw.gdelt_pipeline_steps.status
                END,
                retry_pass = raw.gdelt_pipeline_steps.retry_pass OR EXCLUDED.retry_pass,
                details = raw.gdelt_pipeline_steps.details || EXCLUDED.details
            """,
            (
                run_id,
                event["step_name"],
                event.get("attempt", 1),
                parse_instant(event["occurred_at"]),
                event.get("retry_pass", False),
                Jsonb(event.get("details") or {}),
            ),
        )
        return

    if event_type == "step_finished":
        cur.execute(
            """
            INSERT INTO raw.gdelt_pipeline_steps (
                run_id, step_name, attempt, started_at, finished_at, status,
                exit_code, retry_pass, rows_affected, metrics, error_summary, details
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (run_id, step_name, attempt) DO UPDATE SET
                finished_at = GREATEST(
                    COALESCE(raw.gdelt_pipeline_steps.finished_at, EXCLUDED.finished_at),
                    EXCLUDED.finished_at
                ),
                status = EXCLUDED.status,
                exit_code = EXCLUDED.exit_code,
                retry_pass = raw.gdelt_pipeline_steps.retry_pass OR EXCLUDED.retry_pass,
                rows_affected = COALESCE(EXCLUDED.rows_affected, raw.gdelt_pipeline_steps.rows_affected),
                metrics = raw.gdelt_pipeline_steps.metrics || EXCLUDED.metrics,
                error_summary = COALESCE(EXCLUDED.error_summary, raw.gdelt_pipeline_steps.error_summary),
                details = raw.gdelt_pipeline_steps.details || EXCLUDED.details
            """,
            (
                run_id,
                event["step_name"],
                event.get("attempt", 1),
                parse_instant(event.get("started_at")),
                parse_instant(event["occurred_at"]),
                event["status"],
                event.get("exit_code"),
                event.get("retry_pass", False),
                event.get("rows_affected"),
                Jsonb(event.get("metrics") or {}),
                event.get("error_summary"),
                Jsonb(event.get("details") or {}),
            ),
        )
        if event["step_name"] == "log_archive":
            cur.execute(
                """
                UPDATE raw.gdelt_pipeline_runs
                SET log_archive_status = %s, updated_at = now()
                WHERE run_id = %s
                """,
                (event["status"], run_id),
            )
        return

    if event_type == "run_finished":
        cur.execute(
            """
            UPDATE raw.gdelt_pipeline_runs
            SET finished_at = %s, status = %s, exit_code = %s,
                log_file = COALESCE(%s, log_file),
                metadata = metadata || %s,
                updated_at = now()
            WHERE run_id = %s
            """,
            (
                parse_instant(event["occurred_at"]),
                event["status"],
                event["exit_code"],
                event.get("log_file"),
                Jsonb(event.get("metadata") or {}),
                run_id,
            ),
        )
        return

    raise ValueError(f"Unsupported pipeline DB log event type: {event_type}")


def read_spool_events(paths: list[Path]) -> tuple[list[dict[str, Any]], list[Path]]:
    events: list[dict[str, Any]] = []
    usable_paths: list[Path] = []
    for path in paths:
        try:
            file_events = [
                json.loads(line)
                for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            if not file_events:
                path.unlink(missing_ok=True)
                continue
            events.extend(file_events)
            usable_paths.append(path)
        except (OSError, json.JSONDecodeError) as exc:
            print(f"Keeping unreadable DB-log spool {path.name}: {exc}", file=sys.stderr)
    return events, usable_paths


def flush_spool(spool_dir: Path) -> bool:
    paths = sorted(spool_dir.glob("*.jsonl")) if spool_dir.exists() else []
    events, usable_paths = read_spool_events(paths)
    if not events:
        return True

    try:
        with make_connection() as conn:
            with conn.cursor() as cur:
                if any(event.get("event_type") == "run_started" for event in events):
                    _ensure_ddl(cur)
                for event in events:
                    apply_event(cur, event)
                if any(event.get("event_type") == "run_started" for event in events):
                    cleanup_expired_rows(cur)
        for path in usable_paths:
            path.unlink(missing_ok=True)
            (spool_dir / f"{path.stem}.deferred").unlink(missing_ok=True)
        return True
    except Exception as exc:  # Logging must never fail or block the data pipeline.
        print(
            f"DB logging deferred; queued locally ({type(exc).__name__}: {redact(str(exc))[:300]})",
            file=sys.stderr,
        )
        return False


def cleanup_expired_rows(cur: psycopg.Cursor) -> None:
    try:
        configured_days = int(os.environ.get("PIPELINE_DB_LOG_KEEP_DAYS", "60"))
    except ValueError:
        configured_days = 60
    keep_days = max(60, configured_days)
    cutoff_day = now_ist().date() - timedelta(days=keep_days - 1)
    cutoff = datetime.combine(cutoff_day, time.min, tzinfo=IST)
    cur.execute(
        """
        DELETE FROM raw.gdelt_pipeline_steps
        WHERE run_id IN (
            SELECT run_id FROM raw.gdelt_pipeline_runs WHERE started_at < %s
        )
        """,
        (cutoff,),
    )
    cur.execute("DELETE FROM raw.gdelt_pipeline_runs WHERE started_at < %s", (cutoff,))



def _ddl_missing(cur) -> bool:
    """True if any schema/table/index named in DDL_STATEMENTS is missing.

    The DDL used to run on every run start. As a non-owner role (the crawler's per-lane DB role) Postgres refuses it
    even with IF NOT EXISTS (ownership is checked first), and concurrent loggers deadlocked on the index DDL. Run it
    only when something is actually missing; with everything in place nothing changes.
    """
    cur.execute("SELECT to_regnamespace('raw') IS NULL")
    if cur.fetchone()[0]:
        return True
    names = set()
    for statement in DDL_STATEMENTS:
        names.update(re.findall(r"IF NOT EXISTS\s+(?:raw\.)?([a-z_][a-z0-9_]*)", statement, re.I))
    names.discard("raw")
    for name in sorted(names):
        cur.execute("SELECT to_regclass(%s) IS NULL", (f"raw.{name}",))
        if cur.fetchone()[0]:
            return True
    return False


def _ensure_ddl(cur) -> None:
    if _ddl_missing(cur):
        for statement in DDL_STATEMENTS:
            cur.execute(statement)


def ensure_schema() -> bool:
    try:
        with make_connection() as conn:
            with conn.cursor() as cur:
                _ensure_ddl(cur)
        return True
    except Exception as exc:
        print(
            f"Could not ensure pipeline log tables: {type(exc).__name__}: {redact(str(exc))[:300]}",
            file=sys.stderr,
        )
        return False


def emit_event(spool_dir: Path, event: dict[str, Any], force: bool = False) -> None:
    run_id = event["run_id"]
    append_event(spool_dir, run_id, event)
    deferred = spool_dir / f"{run_id}.deferred"
    if deferred.exists() and not force:
        return
    if not flush_spool(spool_dir):
        deferred.write_text(iso_ist() + "\n", encoding="utf-8")


def offset_for_step(log_file: str | None) -> int:
    if not log_file:
        return 0
    try:
        return Path(log_file).stat().st_size
    except OSError:
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spool-dir", required=True, type=Path)
    subparsers = parser.add_subparsers(dest="action", required=True)

    start = subparsers.add_parser("run-start")
    start.add_argument("--run-id", required=True)
    start.add_argument("--pipeline", required=True)
    start.add_argument("--trigger", default="unspecified")
    start.add_argument("--run-date")
    start.add_argument("--target-date")
    start.add_argument("--window-start")
    start.add_argument("--window-end")
    start.add_argument("--parent-run-id")
    start.add_argument("--log-file")
    start.add_argument("--detail", action="append", default=[])

    step_start = subparsers.add_parser("step-start")
    step_start.add_argument("--run-id", required=True)
    step_start.add_argument("--step", required=True)
    step_start.add_argument("--attempt", type=int, default=1)
    step_start.add_argument("--retry-pass", action="store_true")
    step_start.add_argument("--log-file")
    step_start.add_argument("--detail", action="append", default=[])

    step_end = subparsers.add_parser("step-end")
    step_end.add_argument("--run-id", required=True)
    step_end.add_argument("--step", required=True)
    step_end.add_argument("--attempt", type=int, default=1)
    step_end.add_argument("--exit-code", type=int, required=True)
    step_end.add_argument("--retry-pass", action="store_true")
    step_end.add_argument("--log-file")
    step_end.add_argument("--log-offset", type=int, default=0)
    step_end.add_argument("--detail", action="append", default=[])
    step_end.add_argument("--force-flush", action="store_true")

    run_end = subparsers.add_parser("run-end")
    run_end.add_argument("--run-id", required=True)
    run_end.add_argument("--exit-code", type=int, required=True)
    run_end.add_argument("--log-file")
    run_end.add_argument("--detail", action="append", default=[])
    run_end.add_argument("--force-flush", action="store_true")

    flush = subparsers.add_parser("flush")
    flush.add_argument("--force", action="store_true")
    subparsers.add_parser("ensure-schema")

    args = parser.parse_args()
    try:
        args.spool_dir.mkdir(parents=True, exist_ok=True)
        if args.action == "flush":
            ok = flush_spool(args.spool_dir)
            return 0 if ok else 1
        if args.action == "ensure-schema":
            return 0 if ensure_schema() else 1

        if args.action == "run-start":
            event = {
                "event_type": "run_started",
                "run_id": str(uuid.UUID(args.run_id)),
                "pipeline_name": args.pipeline,
                "trigger_name": args.trigger,
                "run_date": args.run_date,
                "target_date": args.target_date,
                "window_start": args.window_start,
                "window_end": args.window_end,
                "parent_run_id": args.parent_run_id,
                "log_file": args.log_file,
                "metadata": json_details(args.detail),
                "occurred_at": iso_ist(),
            }
            emit_event(args.spool_dir, event)
            return 0

        if args.action == "step-start":
            event = {
                "event_type": "step_started",
                "run_id": str(uuid.UUID(args.run_id)),
                "step_name": args.step,
                "attempt": args.attempt,
                "retry_pass": args.retry_pass,
                "details": json_details(args.detail),
                "occurred_at": iso_ist(),
            }
            emit_event(args.spool_dir, event)
            return 0

        if args.action == "step-end":
            rows, metrics, error_summary = collect_step_metrics(args.log_file, args.log_offset)
            event = {
                "event_type": "step_finished",
                "run_id": str(uuid.UUID(args.run_id)),
                "step_name": args.step,
                "attempt": args.attempt,
                "retry_pass": args.retry_pass,
                "status": "succeeded" if args.exit_code == 0 else "failed",
                "exit_code": args.exit_code,
                "rows_affected": rows,
                "metrics": metrics,
                "error_summary": error_summary,
                "details": json_details(args.detail),
                "started_at": None,
                "occurred_at": iso_ist(),
            }
            emit_event(args.spool_dir, event, force=args.force_flush)
            return 0

        if args.action == "run-end":
            exit_code = args.exit_code
            event = {
                "event_type": "run_finished",
                "run_id": str(uuid.UUID(args.run_id)),
                "status": "succeeded" if exit_code == 0 else "failed",
                "exit_code": exit_code,
                "log_file": args.log_file,
                "metadata": json_details(args.detail),
                "occurred_at": iso_ist(),
            }
            emit_event(args.spool_dir, event, force=args.force_flush)
            return 0

    except Exception as exc:  # A local logging defect is also fail-open.
        print(f"DB log writer error (pipeline continues): {type(exc).__name__}: {redact(str(exc))[:300]}", file=sys.stderr)
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
