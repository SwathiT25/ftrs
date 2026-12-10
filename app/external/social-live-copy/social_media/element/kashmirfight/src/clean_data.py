"""Clean and normalize the persisted KashmirFight archive.

This script is intentionally conservative: it never deletes or rewrites existing
message IDs, preserves the first record for duplicate media URLs, fills known
metadata gaps, and logs genuinely unknown text tiles for manual follow-up.
"""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path, PurePosixPath

from msg_parser import classify_file
import db
import storage
from storage import load_database, save_database

ROOT = Path(__file__).resolve().parent.parent
DATA_PATH = ROOT / "all_data.json"
UNCLASSIFIED_LOG = ROOT / "logs" / "unclassified.log"

MEDIA_URL_FIELDS = ("image_url", "video_url", "document_url", "source_url")
DOCUMENT_PATTERN = re.compile(
    r"(?P<name>.*?)(?P<extension>\.[A-Za-z0-9]{2,5})(?P<size>\d+(?:\.\d+)?\s*[KMG]?B)",
    re.DOTALL,
)
LOADING_PREFIX = re.compile(r"^\s*(?:Loading[\s\u2026\.]+)+", re.IGNORECASE)


def strip_loading_prefix(value):
    if not isinstance(value, str):
        return value
    cleaned = LOADING_PREFIX.sub("", value).strip()
    return cleaned or None


def parse_document_tile(text):
    if not text:
        return None, None
    match = DOCUMENT_PATTERN.search(str(text).strip())
    if not match:
        return None, None
    filename = (match.group("name") + match.group("extension")).strip()
    size = match.group("size").strip()
    return filename, size


def _classify_from_filename(filename):
    return classify_file(filename)


def _set_source_url(record):
    for key in MEDIA_URL_FIELDS:
        candidate = record.get(key)
        if candidate:
            record["source_url"] = candidate
            break
    return record


def clean_record(record, unclassified_log):
    """Normalize a single record without modifying the existing ID."""
    record = dict(record)

    filename = strip_loading_prefix(record.get("media_filename"))
    if filename is not None:
        record["media_filename"] = filename

    _set_source_url(record)

    local_path = record.get("local_path")
    if _missing_file_size(record.get("file_size")) and isinstance(local_path, str):
        relative = PurePosixPath(local_path)
        if not relative.is_absolute() and ".." not in relative.parts and "\\" not in local_path:
            local_file = (ROOT / Path(*relative.parts)).resolve()
            root = ROOT.resolve()
            if root in local_file.parents and local_file.is_file():
                size = local_file.stat().st_size
                if size > 0:
                    record["file_size"] = size

    if record.get("message_type") == "text" and record.get("message_content") is None:
        candidate = record.get("media_filename")
        if candidate:
            media_type, media_mime = _classify_from_filename(candidate)
            if media_type is not None:
                record["message_type"] = media_type
                record["media_type"] = media_mime
        if record.get("message_type") == "text":
            unclassified_log.append({
                "id": record.get("id"),
                "username": record.get("username"),
                "timestamp": record.get("timestamp"),
                "message_content": record.get("message_content"),
                "media_filename": record.get("media_filename"),
                "reason": "unknown_text_tile",
            })

    text = record.get("message_content")
    if isinstance(text, str):
        question = re.sub(r"\s*No votes cast\s*$", "", text.strip(), flags=re.IGNORECASE)
        if record.get("message_type") == "poll":
            record["poll_question"] = question or None
            record["message_content"] = None
        elif text.strip().lower().startswith("no votes cast"):
            record["message_content"] = None

    if record.get("message_type") == "text":
        body = record.get("message_content")
        filename_from_text, size = parse_document_tile(body)
        if filename_from_text and size:
            record["message_type"] = "document"
            record["media_filename"] = filename_from_text
            record["media_type"] = _classify_from_filename(filename_from_text)[1]
            record["file_size"] = size
            record["message_content"] = None

    return record


def _missing_file_size(value):
    return value is None or value == ""


def clean_database(path: Path = DATA_PATH):
    """Clean the archive in the database. IDs are preserved; duplicate media rows are
    moved into the removed_duplicates table (nothing is lost)."""
    data = load_database(path, "KashmirFight")
    messages = data.get("messages", [])
    kept, seen_urls, unclassified, removed = [], {}, [], 0

    for message in sorted(messages, key=lambda item: item.get("id", 0)):
        cleaned = clean_record(message, unclassified)
        url = next(
            (cleaned.get(field) for field in MEDIA_URL_FIELDS if cleaned.get(field)),
            None,
        )
        if url:
            prior = seen_urls.get(url)
            if prior is not None and prior.get("room_id") == cleaned.get("room_id"):
                storage.remove_message(data, cleaned, prior.get("id"), "duplicate_media_url", url)
                removed += 1
                continue
            seen_urls[url] = cleaned
        kept.append(cleaned)

    data["messages"] = kept
    if unclassified:
        UNCLASSIFIED_LOG.parent.mkdir(parents=True, exist_ok=True)
        existing_lines = set()
        if UNCLASSIFIED_LOG.exists():
            existing_lines = set(UNCLASSIFIED_LOG.read_text(encoding="utf-8").splitlines())
        with UNCLASSIFIED_LOG.open("a", encoding="utf-8") as handle:
            for item in unclassified:
                line = json.dumps(item, ensure_ascii=False, sort_keys=True)
                if line not in existing_lines:
                    handle.write(line + "\n")
                    existing_lines.add(line)

    save_database(path, data)
    data["removed_count"] = removed
    return data


@db.tracked("clean_data")
def main():
    parser = __import__("argparse").ArgumentParser(description="Clean the archive and keep duplicate media records in removed_duplicates.")
    parser.add_argument("--path", type=Path, default=DATA_PATH, help="ignored (data is in SQLite)")
    args = parser.parse_args()

    (ROOT / "logs").mkdir(exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[
            logging.StreamHandler(),
            logging.FileHandler(ROOT / "logs" / "clean_data.log", encoding="utf-8"),
        ],
    )

    data = clean_database(args.path)
    logging.info(
        "Archive cleaned: %d messages kept, %d moved to removed_duplicates",
        len(data.get("messages", [])),
        data.get("removed_count", 0),
    )


if __name__ == "__main__":
    main()