#!/usr/bin/env python3
"""Replace feedback_items dated before 2026-10-06 with Feedback_Final_report.xlsx.

Does not write app_feedback or its screenshot column. Reads app_feedback.issue
only to recognise the same observation when feedback_items.description was a
placeholder.

Usage:
    python backend/scripts/reload_feedback_items_before_20261006.py
    python backend/scripts/reload_feedback_items_before_20261006.py --apply
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import re
import shutil
import sys
import uuid
from datetime import date, datetime, time, timezone
from pathlib import Path

import psycopg2
import psycopg2.extras
from openpyxl import load_workbook

CUTOFF = date(2026, 10, 6)
EXCEL_DEFAULT = Path("/mnt/c/Users/tss/OneDrive/Desktop/Feedback_Final_report.xlsx")
REPO = Path(__file__).resolve().parents[2]
BACKEND = REPO / "backend"
UPLOAD_DIR = BACKEND / "feedback_backend" / "uploads" / "feedback"
BACKUP_DIR = REPO / "backups" / "feedback" / "2026-10-10_232719"

EASE = {
    "very easy": "Very Easy",
    "easy": "Easy",
    "neutral": "Neutral",
    "difficult": "Difficult",
    "very difficult": "Very Difficult",
}
SATISFACTION = {
    "very satisfied": "Very Satisfied",
    "satisfied": "Satisfied",
    "neutral": "Neutral",
    "dissatisfied": "Dissatisfied",
    "very dissatisfied": "Very Dissatisfied",
}
FOUND = {"yes": "Yes", "somewhat": "Somewhat", "no": "No"}
EXCEL_STATUS = {
    "closed": "Closed",
    "in progress": "In Progress",
    "open": "Not Started",
    "": "Not Started",
}
SCORE_LABELS = {
    "source div": ("source_diversity", 5),
    "source diversity": ("source_diversity", 5),
    "attribution": ("source_attribution", 5),
    "source attribution": ("source_attribution", 5),
    "factuality": ("factuality", 5),
    "actor acc": ("event_actor_accuracy", 5),
    "event/actor accuracy": ("event_actor_accuracy", 5),
    "timeliness": ("timeliness", 5),
    "consistency": ("consistency", 4),
    "bias": ("bias_flagging", 5),
    "bias flagging": ("bias_flagging", 5),
    "clarity": ("structure_clarity", 5),
    "structure clarity": ("structure_clarity", 5),
    "depth": ("completeness_depth", 5),
    "completeness/depth": ("completeness_depth", 5),
    "calibration": ("confidence_calibration", 5),
    "confidence calibration": ("confidence_calibration", 5),
}
_SCORE_LINE = re.compile(r"^\s*(.+?)\s*:\s*(\d+)\s*/\s*(\d+)\s*$", re.I)
_DMY = re.compile(r"\b(\d{1,2})-(\d{1,2})-(\d{4})\b")


def norm(value) -> str:
    return " ".join(str(value or "").replace("\xa0", " ").split()).casefold()


def blankish(value) -> bool:
    text = str(value or "").strip()
    return text == "" or text == "-"


def choice(value, mapping: dict[str, str], label: str, excel_id) -> str:
    if blankish(value):
        return ""
    key = str(value).strip().casefold()
    if key not in mapping:
        raise SystemExit(f"Excel id {excel_id}: unknown {label} {value!r}")
    return mapping[key]


def parse_scores(raw, excel_id) -> dict:
    scores = {column: None for column, _max in SCORE_LABELS.values()}
    if blankish(raw):
        return scores
    chunks = []
    for line in str(raw).splitlines():
        chunks.extend(part.strip() for part in line.split(";") if part.strip())
    for chunk in chunks:
        if chunk == "-":
            continue
        match = _SCORE_LINE.match(chunk)
        if match:
            label, value = match.group(1).strip().casefold(), int(match.group(2))
        else:
            plain = re.match(r"^\s*(.+?)\s*:\s*(\d+)\s*$", chunk)
            if not plain:
                raise SystemExit(f"Excel id {excel_id}: unreadable score line {chunk!r}")
            label, value = plain.group(1).strip().casefold(), int(plain.group(2))
        if label not in SCORE_LABELS:
            raise SystemExit(f"Excel id {excel_id}: unknown score {label!r}")
        column, limit = SCORE_LABELS[label]
        if not 1 <= value <= limit:
            raise SystemExit(
                f"Excel id {excel_id}: {column}={value} outside 1..{limit}"
            )
        scores[column] = value
    return scores


def _deadline(value, excel_id) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if blankish(value):
        return None
    text = str(value).strip()
    if text.casefold() in ("tbd", "next milestone"):
        return None
    match = _DMY.search(text)
    if match:
        day, month, year = (int(part) for part in match.groups())
        try:
            return date(year, month, day)
        except ValueError as exc:
            raise SystemExit(f"Excel id {excel_id}: bad deadline {value!r}") from exc
    raise SystemExit(f"Excel id {excel_id}: bad deadline {value!r}")


def combine_when(day_value, time_value, excel_id) -> datetime:
    if isinstance(day_value, datetime):
        day = day_value.date()
    elif isinstance(day_value, date):
        day = day_value
    else:
        raise SystemExit(f"Excel id {excel_id}: missing date {day_value!r}")
    clock = time(0, 0, 0)
    if isinstance(time_value, datetime):
        clock = time_value.time()
    elif isinstance(time_value, time):
        clock = time_value
    elif not blankish(time_value):
        try:
            clock = datetime.strptime(str(time_value).strip(), "%H:%M:%S").time()
        except ValueError as exc:
            raise SystemExit(
                f"Excel id {excel_id}: bad time {time_value!r}"
            ) from exc
    return datetime.combine(day, clock, tzinfo=timezone.utc)


def excel_rows(path: Path):
    wb = load_workbook(path, data_only=True)
    ws = wb["Analyst Feedback"]
    images = _images_by_row(ws)
    rows = []
    for excel_row in range(2, ws.max_row + 1):
        serial = ws.cell(excel_row, 1).value
        description = ws.cell(excel_row, 6).value
        if serial is None and blankish(description):
            continue
        serial = int(serial)
        when = combine_when(ws.cell(excel_row, 2).value, ws.cell(excel_row, 3).value, serial)
        if when.date() >= CUTOFF:
            raise SystemExit(f"Excel id {serial} is on or after {CUTOFF}")
        ease = choice(ws.cell(excel_row, 12).value, EASE, "ease", serial)
        satisfaction = choice(ws.cell(excel_row, 13).value, SATISFACTION, "satisfaction", serial)
        found = choice(ws.cell(excel_row, 14).value, FOUND, "found", serial)
        improvements = "" if blankish(ws.cell(excel_row, 10).value) else str(ws.cell(excel_row, 10).value).strip()
        shortcomings = "" if blankish(ws.cell(excel_row, 11).value) else str(ws.cell(excel_row, 11).value).strip()
        good = "" if blankish(ws.cell(excel_row, 15).value) else str(ws.cell(excel_row, 15).value).strip()
        scores = parse_scores(ws.cell(excel_row, 16).value, serial)
        survey = bool(
            ease or satisfaction or found or improvements or shortcomings or good
            or any(value is not None for value in scores.values())
        )
        status_raw = str(ws.cell(excel_row, 9).value or "").strip()
        status_key = status_raw.casefold()
        if status_key not in EXCEL_STATUS:
            raise SystemExit(f"Excel id {serial}: unknown status {status_raw!r}")
        analyst = ws.cell(excel_row, 18).value
        username = ws.cell(excel_row, 4).value
        given_by = str(analyst).strip() if not blankish(analyst) else str(username or "").strip()
        has_raw = str(ws.cell(excel_row, 20).value or "").strip().casefold()
        if has_raw in ("yes", "y", "true", "1"):
            has_issue = True
        elif has_raw in ("no", "n", "false", "0", ""):
            has_issue = has_raw in ("yes", "y", "true", "1")
            if has_raw == "" and not blankish(description):
                has_issue = True
        else:
            raise SystemExit(f"Excel id {serial}: unknown has-issue {has_raw!r}")
        deadline = _deadline(ws.cell(excel_row, 8).value, serial)
        remarks = ws.cell(excel_row, 21).value
        rows.append({
            "excel_row": excel_row,
            "serial_no": serial,
            "when": when,
            "feedback_date": when.date(),
            "username": str(username or "").strip(),
            "given_by": given_by or None,
            "module": str(ws.cell(excel_row, 5).value or "").strip(),
            "description": str(description or "").strip(),
            "images": images.get(excel_row, []),
            "deadline_date": deadline,
            "development_status": EXCEL_STATUS[status_key],
            "improvements": improvements,
            "shortcomings": shortcomings,
            "ease_of_use": ease,
            "satisfaction": satisfaction,
            "found_information": found,
            "good_features": good,
            "scores": scores,
            "source": "app_survey" if survey else "feedback",
            "developer_remarks": None if blankish(remarks) else str(remarks).strip(),
            "has_issue": has_issue,
        })
    wb.close()
    serials = [row["serial_no"] for row in rows]
    if len(serials) != len(set(serials)):
        raise SystemExit("Excel IDs are not unique")
    return rows


def _images_by_row(ws) -> dict[int, list[bytes]]:
    grouped: dict[int, list[bytes]] = {}
    for image in getattr(ws, "_images", []):
        anchor = image.anchor
        origin = getattr(anchor, "_from", None)
        if origin is None:
            continue
        blob = image._data()
        if not blob:
            continue
        grouped.setdefault(int(origin.row) + 1, []).append(blob)
    selected = {}
    for row, blobs in grouped.items():
        unique = []
        seen = set()
        for blob in blobs:
            digest = hashlib.sha256(blob).digest()
            if digest in seen:
                continue
            seen.add(digest)
            unique.append(blob)
        if any(len(blob) > 500_000 for blob in unique):
            unique = [blob for blob in unique if len(blob) >= 160_000]
        selected[row] = unique
    return selected


def load_env() -> dict[str, str]:
    env = {}
    for raw in (BACKEND / ".env").read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if (value.startswith('"') and value.endswith('"')) or (
            value.startswith("'") and value.endswith("'")
        ):
            value = value[1:-1]
        env[key] = value
    return env


def connect():
    env = load_env()
    return psycopg2.connect(
        host=env["NEWS_PG_HOST"],
        port=int(env.get("NEWS_PG_PORT") or "5432"),
        user=env["NEWS_PG_USER"],
        password=env["NEWS_PG_PASSWORD"],
        dbname=env["NEWS_PG_DBNAME"],
    )


def best_excel(text: str, module: str, rows: list[dict]):
    needle = norm(text)
    if not needle or needle == "[app survey]":
        return 0.0, None
    best_score = 0.0
    best = None
    for row in rows:
        if not row["description"] or norm(row["description"]) in ("-",):
            continue
        score = difflib.SequenceMatcher(None, needle, norm(row["description"])).ratio()
        same_module = norm(module) == norm(row["module"])
        if same_module and score > best_score:
            best_score, best = score, row
        elif score >= 0.995 and score > best_score:
            best_score, best = score, row
    return best_score, best


def overlay(rows: list[dict], existing: list[dict]) -> dict:
    """Copy live remarks, deadlines, and non-default statuses onto excel rows."""
    by_serial = {row["serial_no"]: row for row in rows}
    matched = {row["serial_no"]: [] for row in rows}
    unmatched = []
    for item in existing:
        candidates = []
        for label, text in (("description", item["description"]), ("issue", item["issue"])):
            if not text:
                continue
            score, row = best_excel(text, item["module"], rows)
            if row is not None:
                candidates.append((score, label, row))
        if not candidates:
            unmatched.append(item)
            continue
        score, via, row = max(candidates, key=lambda item: item[0])
        same = norm(item["module"]) == norm(row["module"])
        if score >= 0.995 or (same and score >= 0.92):
            matched[row["serial_no"]].append((score, via, item))
        else:
            unmatched.append(item)
    report = []
    for serial, hits in matched.items():
        if not hits:
            continue
        row = by_serial[serial]
        hits.sort(key=lambda hit: hit[2]["updated_at"] or datetime.min.replace(tzinfo=timezone.utc))
        remark_hits = [hit for hit in hits if (hit[2]["developer_remarks"] or "").strip()]
        if remark_hits:
            row["developer_remarks"] = remark_hits[-1][2]["developer_remarks"].strip()
            row["remarks_from_id"] = remark_hits[-1][2]["id"]
        deadline_hits = [hit for hit in hits if hit[2]["deadline_date"]]
        if deadline_hits:
            row["deadline_date"] = deadline_hits[-1][2]["deadline_date"]
            row["deadline_from_id"] = deadline_hits[-1][2]["id"]
        status_hits = [
            hit for hit in hits
            if (hit[2]["development_status"] or "Not Started") != "Not Started"
        ]
        if status_hits:
            row["development_status"] = status_hits[-1][2]["development_status"]
            row["status_from_id"] = status_hits[-1][2]["id"]
        report.append({
            "serial_no": serial,
            "db_ids": [hit[2]["id"] for hit in hits],
            "development_status": row["development_status"],
            "deadline_date": str(row["deadline_date"]) if row["deadline_date"] else None,
            "developer_remarks": row["developer_remarks"],
        })
    enriched_unmatched = [
        {
            "id": item["id"],
            "source": item["source"],
            "module": item["module"],
            "feedback_date": str(item["feedback_date"]),
            "development_status": item["development_status"],
            "deadline_date": str(item["deadline_date"]) if item["deadline_date"] else None,
            "developer_remarks": item["developer_remarks"],
            "description": (item["description"] or "")[:180],
        }
        for item in unmatched
        if (item["development_status"] or "Not Started") != "Not Started"
        or item["deadline_date"]
        or (item["developer_remarks"] or "").strip()
    ]
    return {"mapped": report, "unmatched_with_updates": enriched_unmatched}


def save_images(item_id: int, blobs: list[bytes], user_id, cur) -> list[Path]:
    written = []
    dest = UPLOAD_DIR / str(item_id)
    dest.mkdir(parents=True, exist_ok=True)
    for slot, blob in enumerate(blobs, start=1):
        stored = f"{slot}_{uuid.uuid4().hex}.png"
        path = dest / stored
        path.write_bytes(blob)
        written.append(path)
        cur.execute(
            """
            INSERT INTO feedback_item_images
                (item_id, slot, original_filename, stored_filename, content_type, file_size, uploaded_by)
            VALUES (%s, %s, %s, %s, 'image/png', %s, %s)
            """,
            (item_id, slot, f"excel_{slot}.png", stored, len(blob), user_id),
        )
    return written


def apply(rows: list[dict], mapping: dict) -> dict:
    written_paths: list[Path] = []
    removed_ids: list[int] = []
    conn = connect()
    try:
        with conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute("SELECT COUNT(*) AS n FROM app_feedback")
                app_before = int(cur.fetchone()["n"])
                cur.execute(
                    """
                    SELECT COUNT(*) AS n
                    FROM feedback_question_answers a
                    JOIN feedback_items i ON i.id = a.item_id
                    WHERE i.feedback_date < %s
                    """,
                    (CUTOFF,),
                )
                answers_on_old = int(cur.fetchone()["n"])
                if answers_on_old:
                    raise SystemExit(
                        f"Refusing to delete {answers_on_old} question answers tied to old items"
                    )
                cur.execute(
                    """
                    SELECT i.id, c.id AS clarification_id, c.note, c.meeting_date, c.kind,
                           c.response, c.created_by_id, c.created_at
                    FROM feedback_clarifications c
                    JOIN feedback_items i ON i.id = c.item_id
                    WHERE i.feedback_date < %s
                    """,
                    (CUTOFF,),
                )
                old_notes = [dict(row) for row in cur.fetchall()]
                note_by_db = {}
                for note in old_notes:
                    note_by_db.setdefault(note["id"], []).append(note)
                serial_notes = {}
                for serial, hits_report in (
                    (entry["serial_no"], entry["db_ids"]) for entry in mapping["mapped"]
                ):
                    notes = []
                    for db_id in hits_report:
                        notes.extend(note_by_db.get(db_id, []))
                    if notes:
                        serial_notes[serial] = notes

                cur.execute(
                    """
                    SELECT id FROM feedback_items
                    WHERE feedback_date < %s
                    ORDER BY id
                    """,
                    (CUTOFF,),
                )
                removed_ids = [int(row["id"]) for row in cur.fetchall()]
                cur.execute(
                    """
                    WITH ranked AS (
                        SELECT id,
                               162 + ROW_NUMBER() OVER (ORDER BY feedback_date, id) AS new_serial
                        FROM feedback_items
                        WHERE feedback_date >= %s
                    )
                    UPDATE feedback_items i
                    SET serial_no = ranked.new_serial
                    FROM ranked
                    WHERE i.id = ranked.id
                    """,
                    (CUTOFF,),
                )
                kept = cur.rowcount
                cur.execute(
                    """
                    UPDATE feedback_batches b
                    SET serial_no = i.serial_no
                    FROM feedback_items i
                    WHERE i.batch_id = b.id
                      AND i.feedback_date >= %s
                    """,
                    (CUTOFF,),
                )
                cur.execute(
                    "DELETE FROM feedback_items WHERE feedback_date < %s",
                    (CUTOFF,),
                )
                deleted = cur.rowcount
                cur.execute(
                    """
                    DELETE FROM feedback_batches b
                    WHERE NOT EXISTS (
                        SELECT 1 FROM feedback_items i WHERE i.batch_id = b.id
                    )
                    """
                )
                cur.execute("SELECT id, name FROM feedback_modules")
                modules = {row["name"]: int(row["id"]) for row in cur.fetchall()}
                cur.execute(
                    """
                    SELECT m.name, NULLIF(btrim(r.lead_name), '') AS lead_name, r.lead_user_id
                    FROM feedback_email_routes r
                    JOIN feedback_modules m ON m.id = r.module_id
                    """
                )
                owners = {row["name"]: row for row in cur.fetchall()}
                cur.execute("SELECT id, username FROM app_users")
                users = {
                    str(row["username"]).casefold(): int(row["id"])
                    for row in cur.fetchall()
                    if row["username"]
                }
                for row in rows:
                    module_id = modules.get(row["module"])
                    if not module_id:
                        raise SystemExit(f"Unknown module {row['module']!r} on excel id {row['serial_no']}")
                    owner = owners.get(row["module"])
                    action_by_owner = owner["lead_name"] if owner else None
                    lead_user_id = owner["lead_user_id"] if owner else None
                    entered_by = users.get(row["username"].casefold())
                    status = row["development_status"]
                    if status == "Not Started":
                        workflow, batch_status = "submitted_to_vendor", "Received"
                    else:
                        workflow, batch_status = "in_progress", "In Progress"
                    cur.execute(
                        """
                        INSERT INTO feedback_batches (
                            serial_no, entered_by_id, submitted_at, given_by, status,
                            workflow_stage, development_status, received_date,
                            action_by_owner, developer_remarks, created_at, updated_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        RETURNING id
                        """,
                        (
                            row["serial_no"], entered_by, row["when"], row["given_by"],
                            batch_status, workflow, status, row["feedback_date"],
                            action_by_owner, row["developer_remarks"], row["when"], row["when"],
                        ),
                    )
                    batch_id = int(cur.fetchone()["id"])
                    cur.execute(
                        """
                        INSERT INTO feedback_items (
                            batch_id, serial_no, module_id, module, feedback_date, description,
                            priority, source, given_by, entered_by_id, submitted_at,
                            lead_user_id, received_date, action_by_owner, developer_remarks,
                            development_status, workflow_stage, status, deadline_date,
                            created_at, updated_at, has_issue,
                            ease_of_use, satisfaction, found_information, improvements,
                            good_features, shortcomings,
                            source_diversity, source_attribution, factuality,
                            event_actor_accuracy, timeliness, consistency, bias_flagging,
                            structure_clarity, completeness_depth, confidence_calibration
                        )
                        VALUES (
                            %s, %s, %s, %s, %s, %s,
                            'Medium', %s, %s, %s, %s,
                            %s, %s, %s, %s,
                            %s, %s, %s, %s,
                            %s, %s, %s,
                            %s, %s, %s, %s,
                            %s, %s,
                            %s, %s, %s,
                            %s, %s, %s, %s,
                            %s, %s, %s
                        )
                        RETURNING id
                        """,
                        (
                            batch_id, row["serial_no"], module_id, row["module"],
                            row["feedback_date"], row["description"] or "-",
                            row["source"], row["given_by"], entered_by, row["when"],
                            lead_user_id, row["feedback_date"], action_by_owner,
                            row["developer_remarks"], status, workflow, batch_status,
                            row["deadline_date"], row["when"], row["when"], row["has_issue"],
                            row["ease_of_use"], row["satisfaction"], row["found_information"],
                            row["improvements"], row["good_features"], row["shortcomings"],
                            row["scores"]["source_diversity"], row["scores"]["source_attribution"],
                            row["scores"]["factuality"], row["scores"]["event_actor_accuracy"],
                            row["scores"]["timeliness"], row["scores"]["consistency"],
                            row["scores"]["bias_flagging"], row["scores"]["structure_clarity"],
                            row["scores"]["completeness_depth"], row["scores"]["confidence_calibration"],
                        ),
                    )
                    item_id = int(cur.fetchone()["id"])
                    row["new_id"] = item_id
                    if row["images"]:
                        written_paths.extend(save_images(item_id, row["images"], entered_by, cur))
                    for note in serial_notes.get(row["serial_no"], []):
                        cur.execute(
                            """
                            INSERT INTO feedback_clarifications
                                (batch_id, item_id, note, meeting_date, kind, response,
                                 created_by_id, created_at, updated_at)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                            """,
                            (
                                batch_id, item_id, note["note"], note["meeting_date"],
                                note["kind"], note["response"], note["created_by_id"],
                                note["created_at"], note["created_at"],
                            ),
                        )
                cur.execute(
                    """
                    SELECT serial_no
                    FROM feedback_items
                    WHERE deleted_at IS NULL
                    GROUP BY serial_no
                    HAVING COUNT(*) > 1
                    """
                )
                dupes = [row["serial_no"] for row in cur.fetchall()]
                if dupes:
                    raise SystemExit(f"Duplicate serials after reload: {dupes[:10]}")
                cur.execute("DROP INDEX IF EXISTS uq_feedback_items_source_serial")
                cur.execute(
                    """
                    CREATE UNIQUE INDEX IF NOT EXISTS uq_feedback_items_serial
                    ON feedback_items (serial_no)
                    WHERE deleted_at IS NULL
                    """
                )
                for table, column in (
                    ("feedback_items", "id"),
                    ("feedback_batches", "id"),
                    ("feedback_item_images", "id"),
                    ("feedback_clarifications", "id"),
                ):
                    cur.execute(
                        f"SELECT setval(pg_get_serial_sequence(%s, %s), "
                        f"GREATEST((SELECT COALESCE(MAX({column}), 1) FROM {table}), 1))",
                        (table, column),
                    )
                cur.execute("SELECT COUNT(*) AS n FROM app_feedback")
                app_after = int(cur.fetchone()["n"])
                if app_after != app_before:
                    raise SystemExit("app_feedback row count changed; rolling back")
                cur.execute(
                    """
                    SELECT
                        COUNT(*) AS n,
                        COUNT(*) FILTER (WHERE feedback_date < %s) AS before,
                        COUNT(*) FILTER (WHERE feedback_date >= %s) AS on_after,
                        MIN(serial_no) AS min_s,
                        MAX(serial_no) AS max_s,
                        COUNT(DISTINCT serial_no) AS distinct_s
                    FROM feedback_items
                    WHERE deleted_at IS NULL
                    """,
                    (CUTOFF, CUTOFF),
                )
                summary = dict(cur.fetchone())
                summary["deleted"] = deleted
                summary["kept_renumbered"] = kept
                summary["app_feedback"] = app_after
                if summary["before"] != len(rows) or summary["n"] != summary["distinct_s"]:
                    raise SystemExit(f"Unexpected counts after reload: {summary}")
        return {"summary": summary, "removed_ids": removed_ids, "written": written_paths}
    except Exception:
        for path in written_paths:
            path.unlink(missing_ok=True)
            parent = path.parent
            if parent.is_dir() and not any(parent.iterdir()):
                parent.rmdir()
        raise
    finally:
        conn.close()


def remove_old_image_dirs(removed_ids: list[int]) -> int:
    removed = 0
    for item_id in removed_ids:
        path = UPLOAD_DIR / str(item_id)
        if path.is_dir():
            shutil.rmtree(path)
            removed += 1
    return removed


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--excel", type=Path, default=EXCEL_DEFAULT)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    rows = excel_rows(args.excel)
    conn = connect()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT COUNT(*) AS n FROM app_feedback")
            app_n = int(cur.fetchone()["n"])
            cur.execute(
                """
                SELECT i.id, i.source, i.module, i.feedback_date, i.description,
                       i.development_status, i.deadline_date, i.developer_remarks,
                       i.updated_at, a.issue
                FROM feedback_items i
                LEFT JOIN app_feedback a ON a.id = i.app_survey_id
                WHERE i.feedback_date < %s
                ORDER BY i.id
                """,
                (CUTOFF,),
            )
            existing = [dict(row) for row in cur.fetchall()]
    finally:
        conn.close()
    mapping = overlay(rows, existing)
    image_rows = sum(1 for row in rows if row["images"])
    image_files = sum(len(row["images"]) for row in rows)
    print(
        f"excel={len(rows)} images_rows={image_rows} image_files={image_files} "
        f"existing_before={len(existing)} mapped={len(mapping['mapped'])} "
        f"unmatched_updates={len(mapping['unmatched_with_updates'])} app_feedback={app_n}"
    )
    report_path = BACKUP_DIR / "reload_mapping.json"
    report_path.write_text(
        json.dumps(mapping, indent=2, default=str) + "\n",
        encoding="utf-8",
    )
    print(f"mapping report: {report_path}")
    if not args.apply:
        print("Dry run only. Re-run with --apply to write.")
        return 0
    if not (BACKUP_DIR / "csv" / "feedback_items.csv.gz").is_file():
        raise SystemExit(f"Backup missing: {BACKUP_DIR}")
    result = apply(rows, mapping)
    removed_dirs = remove_old_image_dirs(result["removed_ids"])
    print(json.dumps({**{k: str(v) if isinstance(v, date) else v for k, v in result["summary"].items()},
                      "old_image_dirs_removed": removed_dirs,
                      "new_image_files": len(result["written"])}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
