
"""KashmirFight 2026 public message collector.
Uses Element Desktop UI Automation only. No Matrix API or tokens.
"""

import argparse
import json
import logging
import re
import sys
from pathlib import Path
from datetime import datetime, date, timedelta

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
import room_targets

try:  # central pipeline logging is fail-open: the collector must run without it
    from central_logging.run_scope import central_run, report_run
except Exception:  # pragma: no cover
    def central_run(*_a, **_k):
        return lambda fn: fn

    def report_run(*_a, **_k):
        return None

import db
import storage
from msg_parser import FILE_TILE_RE, classify_file, normalize_time

DATA_FILE = ROOT / "all_data.json"
ROOM_NAME = "KashmirFight"
ROOM_ALIAS = "#KashmirFight:matrix.org"

START_DATE = date(2026, 1, 1)
END_DATE = date(2026, 12, 31)


def setup_logging():
    (ROOT / "logs").mkdir(exist_ok=True)

    # Not logging.basicConfig(): the central run handler is already on the root logger by
    # now, which would turn basicConfig into a no-op and drop the console / run.log handlers.
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for handler in (logging.StreamHandler(),
                    logging.FileHandler(ROOT / "logs" / "run.log", encoding="utf-8")):
        handler.setFormatter(fmt)
        root.addHandler(handler)


WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def day_to_iso(text, today=None):
    """Convert an Element date separator to YYYY-MM-DD.
    Handles 'Thu, Sep 24, 2026', 'today', 'yesterday' and weekday names
    ('Monday' = most recent such weekday before today). Returns None if unknown."""
    today = today or datetime.now().date()
    t = text.strip()
    low = t.lower()
    if low == "today":
        return today.isoformat()
    if low == "yesterday":
        return (today - timedelta(days=1)).isoformat()
    if low in WEEKDAYS:
        back = (today.weekday() - WEEKDAYS.index(low)) % 7 or 7
        return (today - timedelta(days=back)).isoformat()
    for fmt in ("%a, %b %d, %Y", "%A, %B %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(t, fmt).date().isoformat()
        except ValueError:
            pass
    return None


def is_target_year(timestamp):
    """Accept only messages with a confirmed date in our range."""
    if not timestamp:
        return False
    try:
        return START_DATE <= datetime.fromisoformat(timestamp).date() <= END_DATE
    except (ValueError, TypeError):
        return False


def build_record(tile, day, sender):
    """Turn one timeline tile + its day into a record. Nothing is invented:
    timestamp = day + time if the time is visible, else just the day."""
    body = tile.get("body")
    files, links = [], []
    for att in tile.get("attachments", []):
        name, url = att["name"], att.get("url")
        if name.startswith("http"):
            links.append({"url": url or name, "title": None})
        else:
            files.append((name, url))

    filename, file_url = (files[0] if files else (None, None))
    m = FILE_TILE_RE.match(body or "")
    file_size = None
    if m and not filename:
        filename, body = m["name"].strip(), None
        file_size = m["size"].strip()
    mtype, mime = classify_file(filename)
    poll_question = None
    if not mtype:
        observed_classes = " ".join(
            tile.get("control_classes", [])
        ).casefold()
        observed_labels = " ".join(tile.get("control_labels", [])).casefold()
        observed = observed_classes + " " + observed_labels
        if "imagebody_image" in observed:
            mtype = "image"
        elif "audio" in observed_classes or "voice" in observed_classes:
            mtype = "audio"
        elif "video" in observed_classes:
            mtype = "video"
        elif "play" in observed_labels and ("audio" in observed_labels or "voice" in observed_labels):
            mtype = "audio"
        elif "play" in observed_labels and "video" in observed_labels:
            mtype = "video"
        elif "poll" in observed_classes or "poll" in observed_labels:
            mtype = "poll"
    if not mtype:
        mtype = "link" if links else "text"
    if mtype == "poll":
        poll_question = re.sub(
            r"\s*No votes cast\s*$", "", body or "", flags=re.IGNORECASE
        ).strip() or None
        body = None

    time_part = normalize_time(tile.get("time_text"))
    timestamp = f"{day}T{time_part}" if (day and time_part) else day

    return {
        "username": sender, "message_id": None, "message_content": body,
        "timestamp": timestamp, "message_type": mtype,
        "image_url": file_url if mtype == "image" else None,
        "video_url": file_url if mtype == "video" else None,
        "document_url": file_url if mtype == "document" else None,
        "source_url": file_url,
        "media_filename": filename, "media_type": mime, "local_path": None,
        "file_size": file_size,
        "poll_question": poll_question,
        "links": links,
    }


def collect(win_tools, max_scrolls, idle_limit, room=None):
    """Scroll up through history; add new messages and complete older ones."""
    log = logging.getLogger("collect")
    win, ui = win_tools
    timeline = ui.find_timeline(win)
    data = storage.load_database(
        DATA_FILE, room["room_name"] if room else ROOM_NAME
    )
    total_added = total_enriched = idle = 0
    log.info("Collecting messages from %s to %s", START_DATE, END_DATE)

    for i in range(1, max_scrolls + 1):
        batch, current_day, last_sender, reached_start = [], None, None, False

        for ev in ui.read_timeline(timeline):
            if ev["kind"] == "date":
                current_day = day_to_iso(ev["text"])
                last_sender = None                       # new day: header shows sender again
                if current_day and date.fromisoformat(current_day) < START_DATE:
                    reached_start = True
                continue
            if not current_day:                          # day unknown: do not guess
                continue
            sender = ev.get("sender") or last_sender
            last_sender = sender or last_sender
            rec = build_record(ev, current_day, sender)
            if is_target_year(rec["timestamp"]):
                if room is not None:
                    rec["room_name"] = room["room_name"]
                    rec["room_id"] = room["matrix_room_id"]
                batch.append(rec)

        added, enriched = storage.merge_new(data, batch)
        if added or enriched:
            storage.save_database(DATA_FILE, data)       # save after every batch
        total_added += added
        total_enriched += enriched
        idle = 0 if (added or enriched) else idle + 1
        log.info("Scroll %d/%d | seen %d | new %d | completed %d | file total %d",
                 i, max_scrolls, len(batch), added, enriched, len(data["messages"]))

        if reached_start:
            log.info("Reached history before %s.", START_DATE)
            break
        moved = ui.scroll_up(timeline)
        if idle >= idle_limit and not moved:
            log.info("No new data and no timeline movement for %d scrolls.", idle)
            break
    log.info("Run summary: %d added, %d older records completed.", total_added, total_enriched)
    return total_added


def load_rooms():
    """Rooms from PostgreSQL public.monitor_targets (element/channel)."""
    return room_targets.load_rooms()


def _is_matrix_room_id(value):
    return (
        isinstance(value, str)
        and value.startswith("!")
        and len(value) > 1
        and not any(char.isspace() for char in value)
    )


def register_selected_room(name, rooms, matrix_room_id):
    """Find a configured room or persist the selected room and its Matrix ID."""
    matching = next(
        (room for room in rooms
         if room.get("room_name", "").casefold() == name.casefold()),
        None,
    )
    if matching:
        if matching.get("enabled") is False:
            raise ValueError(f"Room {name!r} is disabled in monitor_targets (element/channel)")
        if matching.get("matrix_room_id") not in (None, matrix_room_id):
            raise ValueError(
                f"Configured Matrix ID for {name!r} does not match the entered ID"
            )
        matching["matrix_room_id"] = matrix_room_id
        room = matching
    else:
        ids = [
            room.get("room_id")
            for room in rooms
            if isinstance(room.get("room_id"), int)
            and not isinstance(room.get("room_id"), bool)
        ]
        room = {
            "room_id": max(ids, default=0) + 1,
            "enabled": True,
            "room_name": name,
            "matrix_room_id": matrix_room_id,
        }
        rooms.append(room)
    try:
        room_targets.persist_room(name, matrix_room_id)
    except Exception as exc:
        logging.getLogger("rooms").warning(
            "Room %r was not saved to monitor_targets: %s", name, exc)
    return room


@central_run("element", "element_main_collect", target_type="CHANNEL")
@db.tracked("main_collect")
def main():

    ap = argparse.ArgumentParser()

    ap.add_argument(
        "--element-exe",
        help="Element.exe path if application is not open"
    )

    ap.add_argument(
        "--dump-tree",
        action="store_true"
    )

    ap.add_argument(
        "--max-scrolls",
        type=int,
        default=200
    )

    ap.add_argument(
        "--idle-limit",
        type=int,
        default=5
    )
    ap.add_argument(
        "--room-name",
        help="Select a room by its visible Element room name instead of prompting",
    )
    ap.add_argument(
        "--matrix-room-id",
        help="Real Matrix room ID (for example !abc:matrix.org or !opaqueid)",
    )

    args = ap.parse_args()

    setup_logging()

    log = logging.getLogger("main")

    import element_ui as ui

    try:

        win = ui.connect(args.element_exe)

        if args.dump_tree:
            ui.dump_tree(win)
            log.info("UI tree inspection completed.")
            return

        rooms = load_rooms()
        visible_rooms = ui.list_rooms(win)
        if args.room_name:
            selected = next(
                (
                    (name, control) for name, control in visible_rooms
                    if name.casefold() == args.room_name.casefold()
                ),
                None,
            )
            configured_room = next(
                (
                    room for room in rooms
                    if room.get("room_name", "").casefold()
                    == args.room_name.casefold()
                ),
                None,
            )
            if selected is None:
                active_room_title = win.window_text().split("|", 1)[-1].strip()
                if (
                    configured_room
                    and configured_room.get("enabled", True)
                    and active_room_title.casefold() == args.room_name.casefold()
                ):
                    selected = (args.room_name, None)
                else:
                    raise RuntimeError(
                        f"Room {args.room_name!r} is not visible in Element's room "
                        "list or active window"
                    )
        else:
            enabled = {
                room.get("room_name", "").casefold()
                for room in rooms if room.get("enabled", True)
            }
            choices = [
                (name, control) for name, control in visible_rooms
                if name.casefold() not in {
                    room.get("room_name", "").casefold()
                    for room in rooms if room.get("enabled") is False
                }
            ]
            if not choices:
                raise RuntimeError(
                    "No visible Element room names were found. Expand the room list "
                    "and run --dump-tree if the UI Automation tree does not expose it."
                )
            print("Rooms visible in Element:")
            for index, (name, _control) in enumerate(choices, start=1):
                status = "configured" if name.casefold() in enabled else "new"
                print(f"{index}. {name} ({status})")
            selection = input("Select room number: ").strip()
            if not selection.isdigit() or not 1 <= int(selection) <= len(choices):
                raise ValueError("Invalid room selection")
            selected = choices[int(selection) - 1]

        room_name, room_control = selected
        if room_control is not None:
            ui.select_room(room_control)
        if room_name.casefold() not in win.window_text().casefold():
            raise RuntimeError(
                f"Element did not navigate to the selected room {room_name!r}; "
                f"current window title is {win.window_text()!r}"
            )
        configured_room = next(
            (
                room for room in rooms
                if room.get("room_name", "").casefold() == room_name.casefold()
            ),
            None,
        )
        matrix_room_id = (
            args.matrix_room_id
            or (configured_room or {}).get("matrix_room_id")
            or input(
                f"Enter the real Matrix room ID for {room_name} (starts with !): "
            ).strip()
        )
        if not _is_matrix_room_id(matrix_room_id):
            raise ValueError("Matrix room ID must start with ! and contain no spaces")
        room = register_selected_room(room_name, rooms, matrix_room_id)
        log.info(
            "Collecting from room %s (%s); existing archive records will be retained",
            room["room_name"], room["matrix_room_id"],
        )

        added = collect(
            (win, ui),
            args.max_scrolls,
            args.idle_limit,
            room,
        )

        log.info(
            "Collection completed. %d new messages saved.",
            added
        )
        report_run(targets_loaded=1, targets_processed=1, items_processed=added, items_saved=added)

    except KeyboardInterrupt:

        log.warning(
            "Stopped by user. Previously saved data is intact."
        )

    except Exception:

        log.exception(
            "Stopped because of an error. Check logs."
        )

        sys.exit(1)


if __name__ == "__main__":
    main()
