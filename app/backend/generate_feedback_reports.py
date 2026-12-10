"""Generate one Word document per app_feedback row, with the screenshot
(if any) embedded as an attached image.

Standalone script -- connects to NEWS_PG directly with psycopg2 rather than
importing feedback_backend.store, so it can be run without the FastAPI app
or the rest of the backend booted.

Usage:
    python generate_feedback_reports.py [--out DIR] [--limit N]
"""

from __future__ import annotations

import argparse
import base64
import io
import os
import re
from datetime import datetime

import psycopg2
import psycopg2.extras
from docx import Document
from docx.shared import Pt, Inches, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH

PG = dict(
    host=os.environ.get("NEWS_PG_HOST", "10.10.180.241"),
    port=int(os.environ.get("NEWS_PG_PORT", "13355")),
    user=os.environ.get("NEWS_PG_USER", "news-media"),
    password=os.environ.get("NEWS_PG_PASSWORD", "news-media"),
    dbname=os.environ.get("NEWS_PG_DBNAME", "shaktidb_news"),
)

COLUMNS = (
    "id, name, page, "
    "ease_of_use, satisfaction, found_information, improvements, "
    "has_issue, issue, "
    "source_diversity, source_attribution, factuality, event_actor_accuracy, "
    "timeliness, consistency, bias_flagging, structure_clarity, "
    "completeness_depth, confidence_calibration, "
    "good_features, shortcomings, screenshot, "
    "rating, submitted_by_username, created_at"
)

SCORE_FIELDS = [
    ("source_diversity", "Source Diversity"),
    ("source_attribution", "Source Attribution"),
    ("factuality", "Factuality"),
    ("event_actor_accuracy", "Event/Actor Accuracy"),
    ("timeliness", "Timeliness"),
    ("consistency", "Consistency"),
    ("bias_flagging", "Bias Flagging"),
    ("structure_clarity", "Structure & Clarity"),
    ("completeness_depth", "Completeness & Depth"),
    ("confidence_calibration", "Confidence Calibration"),
]

HEADING_COLOR = RGBColor(0x1F, 0x4E, 0x79)


def fetch_rows(limit: int | None) -> list[dict]:
    conn = psycopg2.connect(connect_timeout=10, **PG)
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            sql = f"SELECT {COLUMNS} FROM app_feedback ORDER BY id"
            if limit:
                sql += f" LIMIT {int(limit)}"
            cur.execute(sql)
            return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def add_field(doc: Document, label: str, value) -> None:
    if value in (None, "", []):
        return
    p = doc.add_paragraph()
    run = p.add_run(f"{label}: ")
    run.bold = True
    p.add_run(str(value))


def add_heading(doc: Document, text: str) -> None:
    h = doc.add_heading(text, level=2)
    for run in h.runs:
        run.font.color.rgb = HEADING_COLOR


def decode_screenshot(data_url: str) -> tuple[bytes, str] | None:
    if not data_url:
        return None
    m = re.match(r"data:image/(\w+);base64,(.+)", data_url, re.DOTALL)
    if not m:
        return None
    ext, b64data = m.group(1), m.group(2)
    try:
        raw = base64.b64decode(b64data)
    except Exception:
        return None
    return raw, ext


def build_doc(row: dict) -> Document:
    doc = Document()

    title = doc.add_heading(f"Feedback Report #{row['id']}", level=0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER

    created = row.get("created_at")
    created_str = created.strftime("%Y-%m-%d %H:%M:%S %Z") if isinstance(created, datetime) else str(created)
    meta = doc.add_paragraph()
    meta.alignment = WD_ALIGN_PARAGRAPH.CENTER
    meta_run = meta.add_run(f"Submitted by {row.get('submitted_by_username') or 'unknown'}  |  {created_str}")
    meta_run.italic = True
    meta_run.font.size = Pt(10)

    doc.add_paragraph()

    # --- Submission overview ---
    add_heading(doc, "Submission Overview")
    add_field(doc, "Name", row.get("name"))
    add_field(doc, "Page / Module", row.get("page"))
    add_field(doc, "Submitted By (username)", row.get("submitted_by_username"))
    add_field(doc, "Overall Rating (1-5)", row.get("rating"))

    # --- Application UX survey ---
    if any(row.get(f) for f in ("ease_of_use", "satisfaction", "found_information", "improvements")):
        add_heading(doc, "Application UX Survey")
        add_field(doc, "Ease of Use", row.get("ease_of_use"))
        add_field(doc, "Satisfaction", row.get("satisfaction"))
        add_field(doc, "Found Information", row.get("found_information"))
        add_field(doc, "Improvements Suggested", row.get("improvements"))

    # --- Issue report ---
    if row.get("has_issue"):
        add_heading(doc, "Issue Reported")
        add_field(doc, "Has Issue", "Yes")
        add_field(doc, "Issue Description", row.get("issue"))

    # --- Chatbot evaluation survey ---
    if any(row.get(f) is not None for f, _ in SCORE_FIELDS):
        add_heading(doc, "Chatbot Evaluation Survey")
        table = doc.add_table(rows=1, cols=2)
        table.style = "Light Grid Accent 1"
        hdr = table.rows[0].cells
        hdr[0].text = "Criterion"
        hdr[1].text = "Score"
        for field, label in SCORE_FIELDS:
            value = row.get(field)
            if value is None:
                continue
            cells = table.add_row().cells
            cells[0].text = label
            cells[1].text = str(value)
        doc.add_paragraph()
        add_field(doc, "Good Features", row.get("good_features"))
        add_field(doc, "Shortcomings", row.get("shortcomings"))

    # --- Screenshot ---
    decoded = decode_screenshot(row.get("screenshot") or "")
    if decoded:
        raw, ext = decoded
        add_heading(doc, "Attached Screenshot")
        try:
            doc.add_picture(io.BytesIO(raw), width=Inches(6))
        except Exception as exc:
            doc.add_paragraph(f"[Could not embed screenshot: {exc}]")

    return doc


def safe_filename(row: dict) -> str:
    created = row.get("created_at")
    date_str = created.strftime("%Y%m%d") if isinstance(created, datetime) else "unknown"
    name = re.sub(r"[^A-Za-z0-9_-]+", "_", (row.get("submitted_by_username") or row.get("name") or "anon")).strip("_")
    page = re.sub(r"[^A-Za-z0-9_-]+", "_", row.get("page") or "General").strip("_")
    return f"feedback_{row['id']:04d}_{date_str}_{name}_{page}.docx"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=os.path.join(os.path.dirname(__file__), "..", "feedback_reports"))
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args()

    out_dir = os.path.abspath(args.out)
    os.makedirs(out_dir, exist_ok=True)

    rows = fetch_rows(args.limit)
    print(f"Fetched {len(rows)} feedback row(s) from app_feedback")

    for row in rows:
        doc = build_doc(row)
        filename = safe_filename(row)
        path = os.path.join(out_dir, filename)
        doc.save(path)
        print(f"  saved {filename}")

    print(f"Done. {len(rows)} document(s) written to {out_dir}")


if __name__ == "__main__":
    main()
