"""Collect message links through the authenticated Element Desktop UI."""
import argparse
import logging
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import element_ui
import main as collector
import db
import storage

DATA_FILE = ROOT / "all_data.json"
LOG_FILE = ROOT / "logs" / "permalinks.log"
LOG = logging.getLogger("permalinks")


def setup_logging():
    (ROOT / "logs").mkdir(exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[
            logging.StreamHandler(),
            logging.FileHandler(LOG_FILE, encoding="utf-8"),
        ],
    )


def _normalize_text(value):
    return " ".join(str(value or "").split())


def _record_key(record):
    """Match messages using sender, exact time, content, and filename."""
    return (
        _normalize_text(record.get("username")).casefold(),
        _normalize_text(record.get("timestamp")),
        _normalize_text(record.get("message_content")),
        _normalize_text(record.get("media_filename")).casefold(),
    )


def _visible(tile):
    """True only when some part of the tile is inside the current screen."""
    try:
        rect = tile.rectangle()
        width, height = element_ui.pyautogui.size()
        return (
            rect.right > 0 and rect.bottom > 0
            and rect.left < width and rect.top < height
        )
    except Exception:
        return False


def _database_index(messages):
    by_key = defaultdict(list)
    for index, record in enumerate(messages):
        by_key[_record_key(record)].append(index)
    return by_key


def _scan_visible(win, timeline, data, by_key, attempted, counts):
    """Capture permalinks for visible tiles that match one database row."""
    current_day = None
    last_sender = None
    for event, tile in element_ui.read_timeline_controls(timeline):
        if event["kind"] == "date":
            current_day = collector.day_to_iso(event["text"])
            last_sender = None
            continue
        if tile is None or not current_day:
            continue

        sender = event.get("sender") or last_sender
        last_sender = sender or last_sender
        candidate = collector.build_record(event, current_day, sender)
        key = _record_key(candidate)
        matches = by_key.get(key, [])
        if not matches:
            counts["unmatched"] += 1
            continue
        if len(matches) != 1:
            if key not in counts["ambiguous_keys"]:
                counts["ambiguous_keys"].add(key)
                LOG.warning(
                    "Ambiguous match: %d records share sender/time/content/filename; skipped.",
                    len(matches),
                )
            continue

        index = matches[0]
        record = data["messages"][index]
        record_id = record.get("id")
        if record.get("message_id") or record_id in attempted:
            continue
        if not _visible(tile):
            continue

        attempted.add(record_id)
        links, reason = element_ui.copy_message_permalink(win, tile)
        if links is None:
            counts["failed"] += 1
            LOG.warning("Record %s: permalink unavailable: %s", record_id, reason)
        else:
            storage.fill_null_fields(record, links)
            counts["linked"] += 1
            LOG.info(
                "Record %s linked to Element message %s (%d/%d).",
                record_id,
                links["message_id"],
                counts["linked"],
                counts["total"],
            )

        # Persist every attempted message, including failures, without losing prior rows.
        storage.save_database(DATA_FILE, data)
        time.sleep(1.2)


def _scroll_to_oldest(timeline, max_scrolls):
    """Start at the oldest loaded position so the forward scan is complete."""
    for _ in range(max_scrolls):
        if not element_ui.scroll_timeline(timeline, "older"):
            return
    LOG.warning("Maximum initial scroll count reached before the oldest position.")


def collect(max_scrolls=200, element_exe=None):
    """Scan the room from oldest to newest and fill permalink fields."""
    win = element_ui.connect(element_exe)
    element_ui.open_room(win, collector.ROOM_ALIAS)
    timeline = element_ui.find_timeline(win)
    data = storage.load_database(DATA_FILE, collector.ROOM_NAME)
    messages = data["messages"]
    by_key = _database_index(messages)

    schema_changed = False
    for record in messages:
        for field in ("room_id", "element_web_link", "element_app_link"):
            if field not in record:
                record[field] = None
                schema_changed = True
    if schema_changed:
        storage.save_database(DATA_FILE, data)

    total = sum(not record.get("message_id") for record in messages)
    counts = {"total": total, "linked": 0, "failed": 0, "unmatched": 0,
              "ambiguous_keys": set()}
    attempted = set()
    _scroll_to_oldest(timeline, max_scrolls)

    for scroll_number in range(max_scrolls + 1):
        _scan_visible(win, timeline, data, by_key, attempted, counts)
        LOG.info(
            "Scan %d/%d | linked %d | failed %d | attempted %d/%d",
            scroll_number,
            max_scrolls,
            counts["linked"],
            counts["failed"],
            len(attempted),
            total,
        )
        if scroll_number == max_scrolls:
            break
        if not element_ui.scroll_timeline(timeline, "newer"):
            break

    LOG.info(
        "Complete: %d linked, %d failed, %d ambiguous identities, %d unmatched observations.",
        counts["linked"],
        counts["failed"],
        len(counts["ambiguous_keys"]),
        counts["unmatched"],
    )
    return counts


@db.tracked("collect_permalinks")
def main():
    parser = argparse.ArgumentParser(
        description="Copy message permalinks from the Element Desktop UI."
    )
    parser.add_argument("--max-scrolls", type=int, default=200)
    parser.add_argument("--element-exe")
    args = parser.parse_args()
    if args.max_scrolls < 1:
        parser.error("--max-scrolls must be at least 1")
    setup_logging()
    try:
        collect(args.max_scrolls, args.element_exe)
    except KeyboardInterrupt:
        LOG.warning("Stopped by user; previously saved message links are intact.")
    except element_ui.pyautogui.FailSafeException:
        LOG.warning("Stopped by pyautogui corner failsafe; prior saves are intact.")
    except Exception:
        LOG.exception("Permalink collection stopped because of an error.")
        raise


if __name__ == "__main__":
    main()
