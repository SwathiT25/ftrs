"""KashmirFight 2026 public message collector.
Reads Element through Playwright: either attaches to your running Element Desktop
(--desktop, reuses its login) or runs headless Element Web with a saved login profile.
No Matrix API or tokens. Every run is recorded in pipeline_runs / pipeline_events;
messages go to all_data.json and to the SQLite archive (rooms, users, messages, media, links).

Run from the kashmirfight folder. Desktop mode: start Element first with the debug port:
    Stop-Process -Name Element
    & "$env:LOCALAPPDATA\\element-desktop\\Element.exe" --remote-debugging-port=9222

    python src\\collect.py --desktop --list-rooms                  (dry run: show rooms)
    python src\\collect.py --desktop --all-rooms                   (every joined room)
    python src\\collect.py --desktop --all-rooms --exclude "Room A,Room B"
    python src\\collect.py --desktop --room-name KashmirFight      (one room)
"""

import argparse
import json
import logging
import re
import sys
from pathlib import Path
from datetime import datetime, date, timedelta

ROOT = Path(__file__).resolve().parent.parent          # kashmirfight/
sys.path.insert(0, str(ROOT / "src"))
import room_targets

try:  # central pipeline logging is fail-open: the collector must run without it
    from central_logging.run_scope import central_run, report_run
except Exception:  # pragma: no cover
    def central_run(*_a, **_k):
        return lambda fn: fn

    def report_run(*_a, **_k):
        return None

import storage
from msg_parser import FILE_TILE_RE, classify_file, normalize_time
from element_pipeline_logger import PipelineRunLogger
from archive_store import ArchiveStore, load_rooms_from_archive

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
        observed_classes = " ".join(tile.get("control_classes", [])).casefold()
        observed_labels = " ".join(tile.get("control_labels", [])).casefold()
        observed = observed_classes + " " + observed_labels
        # Element Web class names (mx_MImageBody, mx_MVideoBody, ...) + old UIA hints
        if "mimagebody" in observed_classes or "imagebody_image" in observed:
            mtype = "image"
        elif "mvideobody" in observed_classes or "video" in observed_classes:
            mtype = "video"
        elif ("maudiobody" in observed_classes or "mvoicemessagebody" in observed_classes
              or "audio" in observed_classes or "voice" in observed_classes):
            mtype = "audio"
        elif "play" in observed_labels and ("audio" in observed_labels or "voice" in observed_labels):
            mtype = "audio"
        elif "play" in observed_labels and "video" in observed_labels:
            mtype = "video"
        elif "mpollbody" in observed_classes or "poll" in observed_classes or "poll" in observed_labels:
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


def collect(web, max_scrolls, idle_limit, room, store=None, run_log=None):
    """Scroll up through history; add new messages and complete older ones.
    Returns (unique_messages_seen, new_messages_added)."""
    log = logging.getLogger("collect")
    data = storage.load_database(DATA_FILE, room["room_name"])
    total_added = total_enriched = idle = 0
    seen_keys = set()
    log.info("[%s] Collecting messages from %s to %s", room["room_name"], START_DATE, END_DATE)

    for i in range(1, max_scrolls + 1):
        batch, current_day, last_sender, reached_start = [], None, None, False

        events = web.read_timeline()
        kinds = {}
        for ev in events:
            kinds[ev["kind"]] = kinds.get(ev["kind"], 0) + 1
        log.info("[%s] Scroll %d: timeline events %s", room["room_name"], i, kinds or "none")
        if events:
            log.info("[%s] oldest date in view: %s", room["room_name"],
                     next((e["text"] for e in events if e["kind"] == "date"), None))

        for ev in events:
            if ev["kind"] == "date":
                current_day = day_to_iso(ev["text"])
                last_sender = None                       # new day: header shows sender again
                if current_day and date.fromisoformat(current_day) < START_DATE:
                    reached_start = True
                continue
            if not current_day:                          # day unknown: do not guess
                continue
            sender = (ev.get("sender") or "").strip() or last_sender
            last_sender = sender or last_sender
            rec = build_record(ev, current_day, sender)
            if is_target_year(rec["timestamp"]):
                rec["room_name"] = room["room_name"]
                rec["room_id"] = room["matrix_room_id"]
                batch.append(rec)
                seen_keys.add((rec["username"], (rec["timestamp"] or "")[:10],
                               rec["message_content"], rec["media_filename"],
                               rec["poll_question"]))

        added, enriched = storage.merge_new(data, batch)
        if added or enriched:
            storage.save_database(DATA_FILE, data)       # save after every batch
        if store is not None and batch:
            store.save(batch)                            # SQLite upsert, never raises
        if run_log is not None:
            run_log.add_rows(added, enriched)            # counts survive a crash
        total_added += added
        total_enriched += enriched
        idle = 0 if (added or enriched) else idle + 1
        log.info("[%s] Scroll %d/%d | seen %d | new %d | completed %d | file total %d",
                 room["room_name"], i, max_scrolls, len(batch), added, enriched,
                 len(data["messages"]))

        if reached_start:
            log.info("Reached history before %s.", START_DATE)
            break
        moved = web.scroll_up()
        if idle >= idle_limit and not moved:
            log.info("No new data and no timeline movement for %d scrolls.", idle)
            break
    log.info("[%s] Run summary: %d added, %d older records completed.",
             room["room_name"], total_added, total_enriched)
    return len(seen_keys), total_added


# ---------------------------------------------------------------- rooms

def load_rooms():
    """Rooms from PostgreSQL public.monitor_targets (element/channel)."""
    return room_targets.load_rooms()


def _is_matrix_ref(value):
    """Matrix room ID (!id:server) or alias (#alias:server)."""
    return (
        isinstance(value, str)
        and value[:1] in ("!", "#")
        and len(value) > 1
        and not any(ch.isspace() for ch in value)
    )


def register_selected_room(name, rooms, matrix_room_id):
    """Find a configured room or persist the selected room and its Matrix ID."""
    matching = next(
        (r for r in rooms if r.get("room_name", "").casefold() == name.casefold()), None
    )
    if matching:
        if matching.get("enabled") is False:
            raise ValueError(f"Room {name!r} is disabled in monitor_targets (element/channel)")
        if matching.get("matrix_room_id") not in (None, matrix_room_id):
            raise ValueError(f"Configured Matrix ID for {name!r} does not match the entered ID")
        matching["matrix_room_id"] = matrix_room_id
        room = matching
    else:
        ids = [
            r.get("room_id") for r in rooms
            if isinstance(r.get("room_id"), int) and not isinstance(r.get("room_id"), bool)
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


def resolve_rooms(args):
    """Never prompts. Priority: CLI room > monitor_targets (element/channel) > default.

    --source is kept for CLI compatibility; rooms always come from monitor_targets."""
    if args.room_name:
        rooms = load_rooms()
        cfg = next((r for r in rooms if r.get("room_name", "").casefold()
                    == args.room_name.casefold()), None)
        ref = args.matrix_room_id or (cfg or {}).get("matrix_room_id") or (
            ROOM_ALIAS if args.room_name.casefold() == ROOM_NAME.casefold() else None)
        if not _is_matrix_ref(ref):
            raise ValueError("Give --matrix-room-id (!id:server or #alias:server) for this room")
        return [register_selected_room(args.room_name, rooms, ref)]

    rooms = [r for r in load_rooms() if r.get("enabled", True)]
    if not rooms:
        rooms = [{"room_id": 1, "enabled": True, "room_name": ROOM_NAME,
                  "matrix_room_id": ROOM_ALIAS}]
    bad = [r for r in rooms if not _is_matrix_ref(r.get("matrix_room_id"))]
    if bad:
        logging.getLogger("main").warning(
            "Skipping rooms without a valid Matrix ID/alias: %s",
            [r.get("room_name") for r in bad])
    return [r for r in rooms if _is_matrix_ref(r.get("matrix_room_id"))]


def discover_rooms(web, args, persist=True):
    """Every room in Element's room list, with its Matrix ID/alias.
    Known rooms (monitor_targets / archive table) keep their stored ID; new ones are
    opened once to read the ID from the URL and are saved to monitor_targets."""
    log = logging.getLogger("discover")
    exclude = {x.strip().casefold() for x in (args.exclude or "").split(",") if x.strip()}

    names = web.list_rooms()
    if not names:
        raise RuntimeError(
            "No rooms found in Element's room list. Make sure the room list is visible "
            "(not collapsed), then run --dump-dom and send me logs/element_dom.html.")
    log.info("Room list shows %d room(s)", len(names))

    cfg_rooms = load_rooms()
    disabled = {r.get("room_name", "").casefold() for r in cfg_rooms if r.get("enabled") is False}
    known = {r["room_name"].casefold(): r["matrix_room_id"]
             for r in load_rooms_from_archive() if r.get("matrix_room_id")}
    for r in cfg_rooms:
        if r.get("matrix_room_id"):
            known.setdefault(r.get("room_name", "").casefold(), r["matrix_room_id"])

    rooms = []
    for name in names:
        key = name.casefold()
        if key in exclude or key in disabled:
            log.info("Skipping %r (excluded/disabled)", name)
            continue
        ref, is_new = known.get(key), False
        if not ref:
            if not web.open_room_by_name(name):
                log.warning("Could not open %r in the room list; skipping", name)
                continue
            ref, is_new = web.current_ref(), True
        if not _is_matrix_ref(ref):
            log.warning("No Matrix ID found for %r (got %r); skipping", name, ref)
            continue
        rooms.append({"room_id": len(rooms) + 1, "enabled": True,
                      "room_name": name, "matrix_room_id": ref})
        if is_new and persist:
            try:
                register_selected_room(name, cfg_rooms, ref)
            except ValueError as exc:
                log.warning("Not saved to monitor_targets: %s", exc)
    return rooms


# ---------------------------------------------------------------- main

@central_run("element", "element_collector", target_type="CHANNEL")
def main():
    ap = argparse.ArgumentParser(description="Element collector (Desktop attach or headless Web)")
    ap.add_argument("--desktop", action="store_true",
                    help="Attach to a running Element Desktop started with "
                         "--remote-debugging-port=9222 (reuses its login)")
    ap.add_argument("--all-rooms", action="store_true",
                    help="Collect every room in Element's room list (includes DMs/private rooms)")
    ap.add_argument("--list-rooms", action="store_true",
                    help="Dry run: print the rooms --all-rooms would collect, then exit")
    ap.add_argument("--exclude",
                    help='Comma-separated room names to skip with --all-rooms, e.g. "Room A,Room B"')
    ap.add_argument("--login", action="store_true",
                    help="Web mode only: one-time headed login; saves the session in the profile")
    ap.add_argument("--no-headless", action="store_true",
                    help="Web mode only: show the browser (debugging)")
    ap.add_argument("--dump-dom", action="store_true",
                    help="Open the room, save logs/element_dom.html + .png, then exit")
    ap.add_argument("--max-scrolls", type=int, default=2000)
    ap.add_argument("--idle-limit", type=int, default=5)
    ap.add_argument("--room-name", help="Collect just this room")
    ap.add_argument("--matrix-room-id",
                    help="Matrix room ID or alias (!abc:matrix.org or #name:matrix.org)")
    ap.add_argument("--source", choices=["auto", "db", "json"], default="auto",
                    help="Ignored (kept for compatibility): rooms always come from monitor_targets")
    args = ap.parse_args()

    setup_logging()
    log = logging.getLogger("main")

    from element_web_ui import ElementWeb

    web = None
    ok_rooms = failed_rooms = 0
    try:
        web = ElementWeb(
            headless=not (args.login or args.no_headless),
            desktop=args.desktop,
        ).start()

        if args.login:
            web.login_interactive()
            log.info("Login step finished.")
            return

        if args.all_rooms or args.list_rooms:
            rooms = discover_rooms(web, args, persist=not args.list_rooms)
            if args.list_rooms:
                for n, r in enumerate(rooms, 1):
                    print(f"{n:3}. {r['room_name']}  ->  {r['matrix_room_id']}")
                print(f"\n{len(rooms)} room(s) would be collected. "
                      'Use --exclude "Name1,Name2" to skip some.')
                return
        else:
            rooms = resolve_rooms(args)
        if not rooms:
            raise RuntimeError("No collectable rooms found")
        log.info("Rooms to collect: %d", len(rooms))

        if args.dump_dom:
            web.goto_room(rooms[0]["matrix_room_id"])
            web.dump(ROOT / "logs")
            return

        with PipelineRunLogger(script="collect.py", args=vars(args)) as run_log:
            store = ArchiveStore(run_id=run_log.run_id)
            for n, room in enumerate(rooms, 1):
                try:
                    log.info("(%d/%d) Collecting from room %s (%s); existing archive records "
                             "will be retained", n, len(rooms), room["room_name"],
                             room["matrix_room_id"])
                    web.goto_room(room["matrix_room_id"])
                    seen, added = collect(web, args.max_scrolls, args.idle_limit,
                                          room, store, run_log)
                    run_log.room_ok(room["room_name"], added)
                    ok_rooms += 1
                except Exception as exc:         # KeyboardInterrupt is not caught here
                    log.exception("Room %s failed", room["room_name"])
                    run_log.room_failed(room["room_name"], exc)
                    failed_rooms += 1
            log.info("Collection completed: %d room(s) ok, %d failed.", ok_rooms, failed_rooms)
            report_run(status=("failed" if not ok_rooms else "partial_success" if failed_rooms else "success"),
                       targets_loaded=len(rooms), targets_processed=ok_rooms + failed_rooms,
                       items_saved=run_log.rows_added, items_processed=run_log.rows_added + run_log.rows_enriched,
                       errors=failed_rooms)

    except KeyboardInterrupt:
        log.warning("Stopped by user. Previously saved data is intact.")
    except Exception:
        log.exception("Stopped because of an error. Check logs.")
        sys.exit(1)
    finally:
        if web is not None:
            web.close()

    if failed_rooms and not ok_rooms:
        sys.exit(1)


if __name__ == "__main__":
    main()