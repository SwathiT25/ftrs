#!/usr/bin/env python3
"""Import completed local automation log blocks into the run/step tables.

Dry-run by default. Pass --apply to insert idempotent summaries for available
logs within the configured 60-day retention window. Raw logs remain untouched.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import uuid
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

import pipeline_db_logger as db_logger


IST = db_logger.IST
DAILY_START_RE = re.compile(r"^===== GDELT daily pipeline started at (\S+) =====$")
DAILY_FINISH_RE = re.compile(r"^===== GDELT daily pipeline finished at (\S+).*?\((.*?)\) =====$")
TRUSTED_START_RE = re.compile(r"^===== trusted article pipeline started at (\S+) =====$")
TRUSTED_FINISH_RE = re.compile(r"^===== trusted article pipeline finished at (\S+).*?\((.*?)\) =====$")
EXIT_PAIR_RE = re.compile(r"([a-z_]+_exit)=(\d+)")
DAILY_STEP_RE = re.compile(r"^--- Step (\d+):\s*(.*?)\s*---$")
TRUSTED_STEP_RE = re.compile(r"^--- Trusted step (\d+):\s*(.*?)\s*---$")
WINDOW_RE = re.compile(r"Target IST window:\s*(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2})-(\d{2}:\d{2})")
DATE_RE = re.compile(r"Target IST date:\s*(\d{4}-\d{2}-\d{2})")
FILENAME_DATE_RE = re.compile(r"_(\d{4}-\d{2}-\d{2})\.log$")


def parse_exits(summary: str) -> dict[str, int]:
    return {key: int(value) for key, value in EXIT_PAIR_RE.findall(summary)}


def parse_window(lines: list[str]) -> tuple[date | None, datetime | None, datetime | None]:
    for line in lines[:8]:
        match = WINDOW_RE.search(line)
        if match:
            target_day = date.fromisoformat(match.group(1))
            start_clock = time.fromisoformat(match.group(2))
            end_clock = time.fromisoformat(match.group(3))
            start = datetime.combine(target_day, start_clock, IST)
            end_day = target_day + timedelta(days=1) if end_clock <= start_clock else target_day
            end = datetime.combine(end_day, end_clock, IST)
            return target_day, start, end
        match = DATE_RE.search(line)
        if match:
            target_day = date.fromisoformat(match.group(1))
            return (
                target_day,
                datetime.combine(target_day, time.min, IST),
                datetime.combine(target_day + timedelta(days=1), time.min, IST),
            )
    return None, None, None


def build_step(
    *,
    run_id: uuid.UUID,
    step_name: str,
    attempt: int,
    exit_code: int | None,
    segment: str,
    source_log: str,
    retry_pass: bool = False,
) -> dict[str, Any]:
    rows, metrics, error_summary = db_logger.collect_step_metrics_from_text(segment)
    status = "succeeded" if exit_code == 0 else "failed"
    if exit_code is None:
        status = "failed"
        error_summary = error_summary or "Historical run ended without a recorded step exit code."
    return {
        "run_id": run_id,
        "step_name": step_name,
        "attempt": attempt,
        "started_at": None,
        "finished_at": None,
        "status": status,
        "exit_code": exit_code,
        "retry_pass": retry_pass,
        "rows_affected": rows,
        "metrics": metrics,
        "error_summary": error_summary,
        "details": {"historical_import": True, "source_log": source_log},
    }


def marker_segments(lines: list[str], pattern: re.Pattern[str]) -> list[tuple[int, int, re.Match[str]]]:
    markers: list[tuple[int, re.Match[str]]] = []
    for index, line in enumerate(lines):
        match = pattern.match(line)
        if match:
            markers.append((index, match))
    return [
        (index, markers[pos + 1][0] if pos + 1 < len(markers) else len(lines), match)
        for pos, (index, match) in enumerate(markers)
    ]


def daily_steps(lines: list[str], exits: dict[str, int], run_id: uuid.UUID, source: str) -> list[dict[str, Any]]:
    names = {
        1: ("gdelt_download_load", "ingest_exit", False),
        2: ("scrape_gdelt_urls", "scrape_exit", False),
        3: ("publication_metadata_inline", "publication_exit", False),
        4: ("opensearch_index_bootstrap", "index_bootstrap_exit", False),
        5: ("opensearch_gdelt", "opensearch_exit", False),
        6: ("trusted_subpipeline", "trusted_pipeline_exit", False),
        7: ("retry_scrape_gdelt", "retry_scrape_exit", True),
        8: ("retry_opensearch_gdelt", "retry_opensearch_exit", True),
    }
    result = []
    for start, end, match in marker_segments(lines, DAILY_STEP_RE):
        number = int(match.group(1))
        if number not in names:
            continue
        name, exit_key, retry = names[number]
        if exit_key not in exits:
            continue
        result.append(
            build_step(
                run_id=run_id,
                step_name=name,
                attempt=1,
                exit_code=exits[exit_key],
                segment="\n".join(lines[start + 1 : end]),
                source_log=source,
                retry_pass=retry,
            )
        )
    return result


def trusted_steps(lines: list[str], exits: dict[str, int], run_id: uuid.UUID, source: str) -> list[dict[str, Any]]:
    markers = marker_segments(lines, TRUSTED_STEP_RE)
    result = []
    for start, end, match in markers:
        number = int(match.group(1))
        if number == 1:
            name, exit_key = "trusted_scrape", "scrape_exit"
        elif number == 2:
            name, exit_key = "trusted_publication_inline", "publication_exit"
        elif number == 3:
            name, exit_key = "trusted_opensearch_setup", "opensearch_exit"
        elif number == 4:
            name, exit_key = "trusted_opensearch_index", "opensearch_exit"
        else:
            continue
        if exit_key not in exits:
            continue
        exit_code = exits[exit_key]
        if number == 3 and any(int(other.group(1)) == 4 for _, _, other in markers):
            exit_code = 0
        result.append(
            build_step(
                run_id=run_id,
                step_name=name,
                attempt=1,
                exit_code=exit_code,
                segment="\n".join(lines[start + 1 : end]),
                source_log=source,
            )
        )
    return result


def split_blocks(path: Path, kind: str, cutoff: date) -> tuple[list[dict[str, Any]], int, bool]:
    match = FILENAME_DATE_RE.search(path.name)
    if not match:
        return [], 0, False
    run_day = date.fromisoformat(match.group(1))
    if run_day < cutoff:
        return [], 0, False

    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    start_re = DAILY_START_RE if kind == "gdelt_daily" else TRUSTED_START_RE
    finish_re = DAILY_FINISH_RE if kind == "gdelt_daily" else TRUSTED_FINISH_RE
    starts = [(index, start_re.match(line)) for index, line in enumerate(lines)]
    starts = [(index, match) for index, match in starts if match]
    records: list[dict[str, Any]] = []
    incomplete = 0

    for block_index, (start_index, start_match) in enumerate(starts, start=1):
        end_index = starts[block_index][0] if block_index < len(starts) else len(lines)
        block = lines[start_index:end_index]
        started_at = datetime.fromisoformat(start_match.group(1)).astimezone(IST)
        finish_match = next((finish_re.match(line) for line in block if finish_re.match(line)), None)
        if not finish_match:
            incomplete += 1
            continue
        finished_at = datetime.fromisoformat(finish_match.group(1)).astimezone(IST)
        exits = parse_exits(finish_match.group(2))
        if not exits:
            incomplete += 1
            continue

        target_date, window_start, window_end = (None, None, None)
        if kind == "gdelt_daily":
            target_date, window_start, window_end = parse_window(block)
        log_archive_status = None
        archive_match = next(
            (re.search(r"Log archive exit:\s*(\d+)", line) for line in block if "Log archive exit:" in line),
            None,
        )
        if archive_match:
            log_archive_status = "succeeded" if int(archive_match.group(1)) == 0 else "failed"

        exit_code = 0 if all(code == 0 for code in exits.values()) else 1
        run_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"gdelt-pipeline-log:{kind}:{path.name}:{block_index}:{started_at.isoformat()}",
        )
        metadata = {
            "historical_import": True,
            "source_log": str(path),
            "log_block_index": block_index,
            "exit_codes": exits,
        }
        record = {
            "run_id": run_id,
            "pipeline_name": kind,
            "trigger_name": "historical_log_import",
            "run_date": run_day,
            "target_date": target_date,
            "window_start": window_start,
            "window_end": window_end,
            "started_at": started_at,
            "finished_at": finished_at,
            "status": "succeeded" if exit_code == 0 else "failed",
            "exit_code": exit_code,
            "host_name": None,
            "parent_run_id": None,
            "log_file": str(path),
            "log_archive_status": log_archive_status,
            "metadata": metadata,
        }
        if kind == "gdelt_daily":
            steps = daily_steps(block, exits, run_id, str(path))
        else:
            steps = trusted_steps(block, exits, run_id, str(path))
        records.append({"run": record, "steps": steps})

    return records, incomplete, True


def load_historical_records(logs_dir: Path, keep_days: int) -> tuple[list[dict[str, Any]], dict[str, int]]:
    today = datetime.now(IST).date()
    cutoff = today - timedelta(days=max(60, keep_days) - 1)
    records: list[dict[str, Any]] = []
    stats = {
        "files": 0,
        "daily_runs": 0,
        "trusted_runs": 0,
        "steps": 0,
        "incomplete": 0,
        "succeeded_runs": 0,
        "failed_runs": 0,
    }
    patterns = (("gdelt_daily", "gdelt_daily_pipeline_*.log"), ("trusted_articles", "trusted_pipeline_*.log"))
    for kind, pattern in patterns:
        for path in sorted(logs_dir.glob(pattern)):
            parsed, incomplete, in_window = split_blocks(path, kind, cutoff)
            if not in_window:
                continue
            stats["files"] += 1
            stats["incomplete"] += incomplete
            records.extend(parsed)
            stats["daily_runs" if kind == "gdelt_daily" else "trusted_runs"] += len(parsed)
            stats["steps"] += sum(len(record["steps"]) for record in parsed)
            stats["succeeded_runs"] += sum(record["run"]["status"] == "succeeded" for record in parsed)
            stats["failed_runs"] += sum(record["run"]["status"] == "failed" for record in parsed)
    return records, stats


def persist(records: list[dict[str, Any]]) -> tuple[int, int]:
    inserted_runs = inserted_steps = 0
    with db_logger.make_connection() as conn:
        with conn.cursor() as cur:
            for statement in db_logger.DDL_STATEMENTS:
                cur.execute(statement)
            run_sql = """
                INSERT INTO raw.gdelt_pipeline_runs (
                    run_id, pipeline_name, trigger_name, run_date, target_date,
                    window_start, window_end, started_at, finished_at, status,
                    exit_code, host_name, parent_run_id, log_file,
                    log_archive_status, metadata
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (run_id) DO NOTHING
                RETURNING 1
            """
            step_sql = """
                INSERT INTO raw.gdelt_pipeline_steps (
                    run_id, step_name, attempt, started_at, finished_at, status,
                    exit_code, retry_pass, rows_affected, metrics, error_summary, details
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (run_id, step_name, attempt) DO NOTHING
                RETURNING 1
            """
            for item in records:
                run = item["run"]
                cur.execute(
                    run_sql,
                    (
                        run["run_id"], run["pipeline_name"], run["trigger_name"],
                        run["run_date"], run["target_date"], run["window_start"],
                        run["window_end"], run["started_at"], run["finished_at"],
                        run["status"], run["exit_code"], run["host_name"],
                        run["parent_run_id"], run["log_file"], run["log_archive_status"],
                        Jsonb(run["metadata"]),
                    ),
                )
                inserted_runs += int(cur.fetchone() is not None)
                for step in item["steps"]:
                    cur.execute(
                        step_sql,
                        (
                            step["run_id"], step["step_name"], step["attempt"],
                            step["started_at"], step["finished_at"], step["status"],
                            step["exit_code"], step["retry_pass"], step["rows_affected"],
                            Jsonb(step["metrics"]), step["error_summary"], Jsonb(step["details"]),
                        ),
                    )
                    inserted_steps += int(cur.fetchone() is not None)
    return inserted_runs, inserted_steps


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--logs-dir", type=Path, default=Path(__file__).resolve().parent.parent / "logs")
    parser.add_argument("--keep-days", type=int, default=60)
    parser.add_argument("--apply", action="store_true", help="write records to Postgres; default is dry-run")
    args = parser.parse_args()

    records, stats = load_historical_records(args.logs_dir, args.keep_days)
    print(json.dumps({**stats, "dry_run": not args.apply}, sort_keys=True))
    if not args.apply:
        print("Dry run only; no database rows were changed. Review the counts, then rerun with --apply.")
        return 0

    try:
        inserted_runs, inserted_steps = persist(records)
    except Exception as exc:
        print(f"Historical log import failed: {type(exc).__name__}: {db_logger.redact(str(exc))[:500]}", file=sys.stderr)
        return 1
    print(json.dumps({"inserted_runs": inserted_runs, "inserted_steps": inserted_steps}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
