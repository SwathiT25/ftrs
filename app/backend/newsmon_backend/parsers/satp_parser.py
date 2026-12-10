"""
satp_parser.py
===============
Parses satp_live.log — the real, live scheduler log written by
live_extraction.py's run_scheduler() loop — into structured pipeline runs.

Format confirmed from the real file:
    2026-08-14 11:57:09,286 [INFO] Creating tables if they do not exist...

The scheduler ticks hourly. Each tick always runs Terrorism Updates and
Incidents. Once per day it also runs Second Sight, Assessments, and
Documents ("Running daily extraction..."); otherwise it logs
"Daily jobs already completed today." and skips them.

We reconstruct that structure from the plain log lines using section
marker phrases the code always logs, since there is no structured
(DB/JSON) tracking layer actually deployed for SATP.
"""
import re
from datetime import datetime
from pathlib import Path

LINE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+ \[(\w+)\] (.*)$")

TICK_START = "Checking SATP live updates..."
TICK_END = "Sleeping for one hour..."
DAILY_START = "Running daily extraction..."
DAILY_SKIPPED = "Daily jobs already completed today."
TOP_LEVEL_FAILURE = "Live extraction failed."

SECTION_MARKERS = {
    "terrorism_updates": re.compile(r"^Checking terrorism updates from"),
    "incidents": re.compile(r"^Checking Incident Timeline"),
    "second_sight": re.compile(r"^Checking Second Sight articles"),
    "assessments": re.compile(r"^Checking assessment updates"),
    "documents": re.compile(r"^Checking Documents"),
}

PIPELINE_LABELS = {
    "terrorism_updates": "Terrorism Updates",
    "incidents": "Incidents",
    "second_sight": "Second Sight",
    "assessments": "Assessments",
    "documents": "Documents",
}

INCIDENT_COUNTRY_RESULT = re.compile(r"^([a-z\-]+) : (No new incidents\.|(\d+) new incident\(s\) inserted\.)$")
TERRORISM_INSERTED = re.compile(r"^(\d+) new terrorism update\(s\) inserted for (\d{4}-\d{2}-\d{2})\.$")
SECOND_SIGHT_INSERTED = re.compile(r"^(\d+) new Second Sight article\(s\) inserted\.$")
FETCHING_INCIDENT_URL = re.compile(r"^Fetching incidents: .*/terrorist-activity/([a-z\-]+)-[A-Za-z]{3}-\d{4}$")


def _parse_lines(path: Path):
    """Yield (timestamp, level, message) tuples, merging traceback / wrapped
    continuation lines into the previous entry so nothing is lost or
    mis-parsed as a new event."""
    entries = []
    if not path.exists():
        return entries
    with open(path, "r", errors="replace") as f:
        for raw_line in f:
            line = raw_line.rstrip("\n")
            m = LINE_RE.match(line)
            if m:
                ts = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
                entries.append({"ts": ts, "level": m.group(2), "msg": m.group(3)})
            else:
                if entries and line.strip():
                    entries[-1]["msg"] += "\n" + line
                # else: ignore leading noise like "nohup: ignoring input"
    return entries


def parse_satp_live_log(path: Path):
    """
    Returns a dict: { pipeline_key: [run, run, ...] }
    Each run: {
        pipeline, started_at, finished_at, status, rows_new, warnings,
        errors, detail, items (optional per-item breakdown)
    }
    """
    entries = _parse_lines(path)
    runs = {key: [] for key in PIPELINE_LABELS}

    current_section = None
    section_start = None
    section_rows_new = 0
    section_warnings = []
    section_errors = []
    last_fetch_country = None
    tick_failed = False
    scheduler_failures = []

    def close_section(end_ts):
        nonlocal current_section, section_start, section_rows_new, section_warnings, section_errors
        if current_section is None:
            return
        status = "SUCCESS"
        if section_errors:
            status = "FAILED"
        elif section_warnings:
            status = "PARTIAL"
        runs[current_section].append({
            "pipeline": current_section,
            "label": PIPELINE_LABELS[current_section],
            "started_at": section_start.isoformat(),
            "finished_at": end_ts.isoformat(),
            "status": status,
            "rows_new": section_rows_new,
            "warnings": section_warnings,
            "errors": section_errors,
        })
        current_section = None
        section_start = None
        section_rows_new = 0
        section_warnings = []
        section_errors = []

    for entry in entries:
        msg, ts, level = entry["msg"], entry["ts"], entry["level"]

        if msg.startswith(TOP_LEVEL_FAILURE):
            tick_failed = True
            scheduler_failures.append({
                "ts": ts.isoformat(),
                "raw": msg,
            })
            if current_section:
                section_errors.append({"ts": ts.isoformat(), "raw": msg})
            continue

        matched_section = None
        for key, pattern in SECTION_MARKERS.items():
            if pattern.match(msg):
                matched_section = key
                break

        if matched_section:
            close_section(ts)
            current_section = matched_section
            section_start = ts
            continue

        if msg == DAILY_SKIPPED or msg == TICK_END or msg == TICK_START or msg == DAILY_START:
            close_section(ts)
            continue

        if current_section is None:
            continue

        if level == "WARNING":
            section_warnings.append({"ts": ts.isoformat(), "raw": msg})
            continue
        if level == "ERROR":
            section_errors.append({"ts": ts.isoformat(), "raw": msg})
            continue

        if current_section == "terrorism_updates":
            m = TERRORISM_INSERTED.match(msg)
            if m:
                section_rows_new += int(m.group(1))
        elif current_section == "incidents":
            m = INCIDENT_COUNTRY_RESULT.match(msg)
            if m and m.group(3):
                section_rows_new += int(m.group(3))
        elif current_section == "second_sight":
            m = SECOND_SIGHT_INSERTED.match(msg)
            if m:
                section_rows_new += int(m.group(1))

    if entries:
        close_section(entries[-1]["ts"])

    return runs, scheduler_failures


def load_all_satp_data(log_dir: Path):
    """Entry point used by the API layer."""
    live_log = log_dir / "satp_live.log"
    runs, scheduler_failures = parse_satp_live_log(live_log)
    return runs, scheduler_failures
