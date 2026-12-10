"""Wipe feedback_items and re-import rows from app_feedback into feedback_items.

description = app_feedback.issue (exact). All survey questions / textboxes are
copied into matching feedback_items columns. Does not modify app_feedback.

    python -m feedback_backend.import_app_survey_into_feedback
    python -m feedback_backend.import_app_survey_into_feedback --dry-run
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import psycopg2.extras

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from feedback_backend.customer_store import (  # noqa: E402
    COMMON_MODULE_NAME,
    _default_dev_status,
    _next_serial,
)
from feedback_backend.store import connection, ensure_customer_schema, ensure_feedback_schema  # noqa: E402

PAGE_TO_MODULE = {
    "news media": "News Media",
    "social media": "Social Media",
    "ads-b data": "Flight Tracking",
    "adsb data": "Flight Tracking",
    "satellite imagery": "Satellite Imagery Change Detection",
}

SCORE_FIELDS = (
    "source_diversity",
    "source_attribution",
    "factuality",
    "event_actor_accuracy",
    "timeliness",
    "consistency",
    "bias_flagging",
    "structure_clarity",
    "completeness_depth",
    "confidence_calibration",
)


def _module_name_for_page(page: str | None) -> str:
    key = (page or "").strip().lower()
    return PAGE_TO_MODULE.get(key) or COMMON_MODULE_NAME


def _feedback_date(row: dict) -> date:
    created = row.get("created_at")
    if isinstance(created, datetime):
        return created.date()
    if isinstance(created, date):
        return created
    return date.today()


def _ensure_modules(cur) -> dict[str, int]:
    cur.execute("SELECT id, name FROM feedback_modules")
    modules = {row["name"]: int(row["id"]) for row in cur.fetchall()}
    if COMMON_MODULE_NAME not in modules:
        cur.execute(
            """
            INSERT INTO feedback_modules (name)
            VALUES (%s)
            ON CONFLICT (name) DO NOTHING
            RETURNING id, name
            """,
            (COMMON_MODULE_NAME,),
        )
        row = cur.fetchone()
        if not row:
            cur.execute(
                "SELECT id, name FROM feedback_modules WHERE name = %s",
                (COMMON_MODULE_NAME,),
            )
            row = cur.fetchone()
        modules[row["name"]] = int(row["id"])
    return modules


def run(*, dry_run: bool = False) -> int:
    ensure_feedback_schema()
    ensure_customer_schema()
    with connection() as conn:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute(
            f"""
            SELECT id, name, page, ease_of_use, satisfaction, found_information,
                   has_issue, issue, improvements, good_features, shortcomings,
                   {", ".join(SCORE_FIELDS)},
                   submitted_by_user_id, submitted_by_username, created_at
            FROM app_feedback
            ORDER BY id
            """
        )
        surveys = list(cur.fetchall())
        cur.execute("SELECT COUNT(*) AS n FROM feedback_items WHERE deleted_at IS NULL")
        active_before = int(cur.fetchone()["n"])
        modules = _ensure_modules(cur)

        print(f"app_feedback rows: {len(surveys)}")
        print(f"active feedback_items before: {active_before}")
        if dry_run:
            print(f"dry-run: would soft-delete active items, then insert {len(surveys)}")
            for row in surveys[:5]:
                issue = (row.get("issue") or "").strip()
                print(
                    " sample:",
                    _module_name_for_page(row.get("page")),
                    "| issue:",
                    (issue[:70] + "…") if len(issue) > 70 else (issue or "(empty)"),
                )
            return 0

        cur.execute(
            """
            UPDATE feedback_items
            SET deleted_at = now(), updated_at = now()
            WHERE deleted_at IS NULL
            """
        )
        print(f"soft-deleted feedback_items: {cur.rowcount}")

        now = datetime.now(timezone.utc)
        today = date.today()
        initial_status = _default_dev_status(cur)
        imported = 0
        for row in surveys:
            module_name = _module_name_for_page(row.get("page"))
            module_id = modules.get(module_name) or modules[COMMON_MODULE_NAME]
            if module_id == modules[COMMON_MODULE_NAME]:
                module_name = COMMON_MODULE_NAME
            serial = _next_serial(cur, "feedback")
            # Description matches App Survey issue column exactly.
            description = (row.get("issue") or "").strip()
            given_by = (row.get("submitted_by_username") or row.get("name") or "User").strip()
            entered_by = row.get("submitted_by_user_id")
            feedback_date = _feedback_date(row)
            created = row.get("created_at")
            if isinstance(created, datetime):
                given_at = created if created.tzinfo else created.replace(tzinfo=timezone.utc)
            else:
                given_at = now
            has_issue = bool(row.get("has_issue")) if row.get("has_issue") is not None else bool(description)

            cur.execute(
                """
                INSERT INTO feedback_batches (
                    serial_no, entered_by_id, submitted_at, given_by, status, workflow_stage,
                    development_status, customer_submitted_at, customer_submitted_by_id,
                    received_date, reviewed_by
                )
                VALUES (
                    %s, %s, %s, %s, 'Received', 'submitted_to_vendor', %s,
                    %s, %s, %s, NULL
                )
                RETURNING id
                """,
                (serial, entered_by, given_at, given_by, initial_status, given_at, entered_by, today),
            )
            batch_id = int(cur.fetchone()["id"])
            cur.execute(
                """
                INSERT INTO feedback_items (
                    batch_id, serial_no, module_id, feedback_date, description,
                    priority, source, given_by, entered_by_id, submitted_at,
                    development_status, received_date
                )
                VALUES (
                    %s, %s, %s, %s, %s,
                    'Medium', 'feedback', %s, %s, %s,
                    %s, %s
                )
                """,
                (
                    batch_id,
                    serial,
                    module_id,
                    feedback_date,
                    description,
                    given_by,
                    entered_by,
                    given_at,
                    initial_status,
                    today,
                ),
            )
            imported += 1

        print(f"imported from app_feedback: {imported}")
        return imported


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    run(dry_run=args.dry_run)


if __name__ == "__main__":
    main()
