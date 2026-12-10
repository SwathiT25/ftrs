"""Rocket.Chat channel collector (REST API, headless - no browser).

Default: collects the last 24 hours of messages from every enabled channel in
monitor_targets (rocketchat/channel), skips anything already in the DB (24h dedup), saves new
messages to rocketchat_messages and records the run in scraper_runs
(visible through the rocketchat_pipeline_run view).

The database is REQUIRED. If it is unreachable or the tables are missing the
run stops immediately (exit code 2) instead of silently writing JSON only.

    python rocketchat_data.py                # last 24 hours (default)
    python rocketchat_data.py --hours 48     # custom window
    python rocketchat_data.py --full         # whole history
    python rocketchat_data.py --no-images    # skip image downloads
    python rocketchat_data.py --no-db        # explicit opt-out: JSON/log output only
    python rocketchat_data.py --headless     # accepted no-op (REST only, always headless)

Exit codes: 0 ok | 1 failed or some channels failed to save to the DB |
            2 database unavailable | 130 interrupted

Logs are monthly (UTC):  logs/.logs/rocketchat_audit_YYYY-MM.log
                         logs/.logs/channel_information_YYYY-MM.log
JSON output:             <OUTPUT_DIR>/rocket_chat_research_data_last24h.json   (per run)
                         <OUTPUT_DIR>/rocketchat_YYYY-MM.json                  (monthly, merged, deduped)
"""
import argparse
import json
import logging
import os
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlencode

import requests

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))

from utils.db_env import load_env, first_env  # noqa: E402

load_env(BASE_DIR)

from channels import get_enabled_channels, load_settings  # noqa: E402
from image_downloader import (  # noqa: E402
    OUTPUT_DIR,
    extract_media,
    download_attachment,
    save_image_report,
)
from utils.audit_log import setup_audit_logging, audit  # noqa: E402

BASE_URL = first_env(
    "ROCKET_CHAT_BASE_URL", "ROCKET_CHAT_URL", "ROCKET_URL",
    default="https://open.rocket.chat",
).rstrip("/")
TOKEN = first_env("ROCKET_CHAT_AUTH_TOKEN", "ROCKET_AUTH_TOKEN")
USER_ID = first_env("ROCKET_CHAT_USER_ID", "ROCKET_USER_ID")

CHANNEL_FILE = "monitor_targets (rocketchat/channel)"
MAX_PAGE_SIZE = 100  # Rocket.Chat caps `count` (API_Upper_Count_Limit, default 100)

# ---- monthly logs: logs/.logs/<name>_YYYY-MM.log ---------------------------
LOG_DIR = BASE_DIR / "logs" / ".logs"


def monthly_stamp(when=None):
    when = when or datetime.now(timezone.utc)
    return when.strftime("%Y-%m")


def monthly_log_path(stem, when=None):
    """Computed at call time (not import time) so month rollovers are honoured."""
    return LOG_DIR / f"{stem}_{monthly_stamp(when)}.log"


REPORT_FILE = str(OUTPUT_DIR / "other_channels_test_report.json")
SUMMARY_FILE = str(OUTPUT_DIR / "collection_summary.json")
OUTPUT_FILE = str(OUTPUT_DIR / "rocket_chat_research_data.json")

log = logging.getLogger("rocketchat")


def init_logging(audit_log_file, run_id):
    """Wire the monthly audit log into the scraper; fall back to a plain file handler."""
    try:
        setup_audit_logging(audit_log_file, run_id)
    except Exception as error:  # noqa: BLE001
        print(f"[LOG] setup_audit_logging failed ({error}); using fallback file handler")

    if not (log.handlers or logging.getLogger().handlers):
        handler = logging.FileHandler(audit_log_file, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s"))
        log.addHandler(handler)
        log.setLevel(logging.INFO)


def save_json(filename, data):
    """Atomic JSON write (temp file + replace) so a crash never leaves a half file."""
    tmp = f"{filename}.tmp"
    with open(tmp, "w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)
    os.replace(tmp, filename)


def merge_monthly_json(path, new_messages, run_id, collected_at):
    """Append new messages into the cumulative monthly JSON, deduped by message_id."""
    existing = []
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as file:
                existing = json.load(file).get("messages", [])
        except (OSError, ValueError):
            log.warning(f"[OUTPUT] Could not read {path}; starting a fresh monthly file")
            existing = []

    known = {m.get("message_id") for m in existing}
    added = [m for m in new_messages if m.get("message_id") not in known]
    merged = existing + added

    save_json(path, {
        "schema_version": "2.1",
        "source": "Rocket.Chat REST API",
        "month": os.path.basename(path).replace("rocketchat_", "").replace(".json", ""),
        "last_run_id": str(run_id),
        "updated_at": collected_at,
        "message_count": len(merged),
        "messages": merged,
    })
    return len(added), len(merged)


def parse_ts(value):
    """Rocket.Chat ISO timestamp -> aware datetime, or None if unparseable."""
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def channel_link(room_id, channel_name):
    """Rocket.Chat room deep link."""
    query = urlencode({
        "host": BASE_URL.removeprefix("https://").removeprefix("http://"),
        "rid": room_id,
        "path": "channel/" + quote(channel_name or "", safe=""),
    })
    return "https://go.rocket.chat/room?" + query


def user_chat_link(username):
    if not username:
        return None
    return BASE_URL + "/direct/" + quote(username, safe="")


def get_user_details(session, user_id, cache):
    """Fetch basic user details once per user."""
    if not user_id:
        return None
    if user_id in cache:
        return cache[user_id]

    try:
        response = session.get(
            f"{BASE_URL}/api/v1/users.info",
            params={"userId": user_id},
            timeout=20,
        )
        if response.status_code != 200:
            cache[user_id] = None
            return None

        payload = response.json()
        user = payload.get("user", {})
        if not payload.get("success") or not user:
            cache[user_id] = None
            return None

        details = {
            "user_id": user.get("_id"),
            "name": user.get("name"),
            "username": user.get("username"),
            "nickname": user.get("nickname"),
            "bio": user.get("bio"),
            "profile_chat_url": user_chat_link(user.get("username")),
        }
        details = {k: v for k, v in details.items() if v is not None}
        cache[user_id] = details
        time.sleep(0.2)
        return details

    except (requests.RequestException, ValueError):
        cache[user_id] = None
        return None


def write_channel_log(channel_log_file, output_channels, report_rows, collected_at, run_id, window_label):
    """Append a readable report of this run to the monthly channel log."""
    with open(channel_log_file, "a", encoding="utf-8") as fh:
        fh.write("\n" + "#" * 70 + "\n")
        fh.write("ROCKET.CHAT CHANNEL INFORMATION LOG\n")
        fh.write("=" * 70 + "\n")
        fh.write(f"Run ID           : {run_id}\n")
        fh.write(f"Workspace        : {BASE_URL}\n")
        fh.write(f"Window           : {window_label}\n")
        fh.write(f"Generated (UTC)  : {collected_at}\n")
        fh.write(f"Channels         : {len(output_channels)}\n")

        for channel in output_channels:
            messages = channel.get("messages", [])
            fh.write("\n" + "=" * 70 + "\n")
            fh.write(f"Channel name : {channel.get('channel_name') or 'Unknown'}\n")
            fh.write(f"Room ID      : {channel.get('channel_id') or 'Unknown'}\n")
            fh.write(f"Channel URL  : {channel.get('channel_url') or 'Not available'}\n")
            fh.write(f"New messages : {len(messages)}\n")

            for message in messages:
                person = message.get("person") or {}
                fh.write("-" * 50 + "\n")
                fh.write(f"Message ID   : {message.get('message_id')}\n")
                fh.write(f"Timestamp    : {message.get('timestamp')}\n")
                fh.write(f"Type         : {message.get('message_type') or 'Regular message'}\n")
                fh.write(f"Posted by    : {person.get('name') or person.get('username') or 'Unknown'}\n")
                fh.write(f"Text         : {message.get('text') or '[No text]'}\n")

                attachments = message.get("attachments", [])
                if not attachments:
                    fh.write("Attachments  : none\n")
                for attachment in attachments:
                    fh.write(
                        f"Attachment   : {attachment.get('file_name') or 'Unknown'} | "
                        f"{attachment.get('type') or 'Unknown'} | "
                        f"{attachment.get('download_status', 'Not attempted')}\n"
                    )

        fh.write("\n" + "=" * 70 + "\nCOLLECTION RESULTS\n" + "=" * 70 + "\n")
        for row in report_rows:
            fh.write(
                f"Channel: {row.get('channel_name', 'Unknown')} | "
                f"Status: {row.get('result', 'Unknown')} | "
                f"HTTP: {row.get('http_status') or 'N/A'} | "
                f"New: {row.get('messages_collected', 0)} | "
                f"Duplicates: {row.get('duplicates', 0)}\n"
            )
            if row.get("error_type"):
                fh.write(f"Details: {row['error_type']}\n")

        fh.write(
            f"\nChannels tested: {len(report_rows)} | "
            f"Successful: {sum(r.get('result') == 'SUCCESS' for r in report_rows)} | "
            f"New messages: {sum(c.get('message_count', 0) for c in output_channels)}\n"
        )


class _NullRunLogger:
    """Used ONLY with --no-db: JSON/log output still works, nothing touches the database."""
    run_id = uuid.uuid4()

    def __getattr__(self, _name):
        return lambda *a, **k: None


def _retry_wait(response, attempt):
    """Seconds to wait after HTTP 429 (Retry-After may be missing or not a number)."""
    try:
        return max(0.0, float(response.headers.get("Retry-After")))
    except (TypeError, ValueError):
        return 5.0 * (attempt + 1)


def _fetch_history(session, room_id, page_size, pause, oldest=None):
    """Page through channels.history. Returns (messages, http_status, outcome)."""
    raw_messages = []
    offset = 0
    status = None
    page_size = max(1, min(int(page_size), MAX_PAGE_SIZE))

    while True:
        params = {"roomId": room_id, "count": page_size, "offset": offset}
        if oldest:
            params["oldest"] = oldest
            params["inclusive"] = "false"

        response = None
        for attempt in range(3):
            response = session.get(
                f"{BASE_URL}/api/v1/channels.history", params=params, timeout=30
            )
            if response.status_code == 429 and attempt < 2:
                wait = _retry_wait(response, attempt)
                audit(log, "LIMIT", f"HTTP 429 on {room_id}; waiting {wait:.0f}s", logging.WARNING)
                response.close()
                time.sleep(wait)
                continue
            break

        status = response.status_code

        if status == 401:
            return raw_messages, status, "UNAUTHORIZED"
        if status == 403:
            return raw_messages, status, "ACCESS_DENIED"

        response.raise_for_status()
        payload = response.json()

        if payload.get("success") is not True:
            return raw_messages, status, "API_ERROR"

        page_messages = payload.get("messages", [])
        if not page_messages:
            break  # only an empty page ends paging (server may cap count below page_size)

        raw_messages.extend(page_messages)
        offset += len(page_messages)
        audit(log, "API", f"{room_id}: retrieved {len(raw_messages)} messages so far")
        time.sleep(pause)

    return raw_messages, status, "OK"


def _count_rows_for_run(engine, run_id):
    """How many rocketchat_messages rows carry this run_id (post-run DB verification)."""
    from sqlalchemy import text

    with engine.connect() as conn:
        return conn.execute(
            text("SELECT COUNT(*) FROM rocketchat_messages WHERE run_id = CAST(:r AS uuid)"),
            {"r": str(run_id)},
        ).scalar()


def main():
    parser = argparse.ArgumentParser(description="Rocket.Chat channel collector")
    parser.add_argument("--hours", type=int, default=24,
                        help="only fetch messages from the last N hours (default 24)")
    parser.add_argument("--full", action="store_true", help="fetch the whole history instead of a window")
    parser.add_argument("--incremental", action="store_true",
                        help="deprecated alias for the default 24h window (kept for schedulers)")
    parser.add_argument("--headless", action="store_true",
                        help="no-op: this collector is REST-only and always headless")
    parser.add_argument("--no-images", action="store_true", help="do not download image attachments")
    parser.add_argument("--no-db", action="store_true",
                        help="explicit opt-out of the database (JSON/log output only)")
    args = parser.parse_args()

    if args.hours <= 0:
        parser.error("--hours must be greater than 0")

    started = time.time()
    now_utc = datetime.now(timezone.utc)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)

    # ---- monthly paths (resolved at run time) ---------------------------------
    audit_log_file = monthly_log_path("rocketchat_audit", now_utc)
    channel_log_file = monthly_log_path("channel_information", now_utc)
    monthly_json_file = str(OUTPUT_DIR / f"rocketchat_{monthly_stamp(now_utc)}.json")

    # ---- collection window --------------------------------------------------
    oldest = None
    window_start = None
    if args.full:
        window_label = "full history"
    else:
        window_start = now_utc - timedelta(hours=args.hours)
        oldest = window_start.isoformat(timespec="milliseconds").replace("+00:00", "Z")
        window_label = f"last {args.hours}h (since {oldest})"

    # ---- run logger + database (FAIL-CLOSED: DB is required) ---------------
    run_logger = _NullRunLogger()
    db = None

    if not args.no_db:
        try:
            from utils.pipeline_logger import RocketChatPipelineRunLogger
            from utils.db_writer import RocketChatDB

            run_logger = RocketChatPipelineRunLogger()
            db = RocketChatDB(run_logger.engine, BASE_URL)
        except Exception as error:  # noqa: BLE001
            print(f"[DB] FATAL: database is required but unavailable: {type(error).__name__}: {error}")
            print("[DB] Check DATABASE settings in .env and create the tables first:")
            print('[DB]   psql "postgresql://USER:PASSWORD@HOST:PORT/DBNAME" -f utils/sql/rocketchat_tables.sql')
            print("[DB] (use --no-db only if you really want JSON-only output)")
            sys.exit(2)

    run_id = run_logger.run_id
    init_logging(audit_log_file, run_id)
    audit(log, "EXECUTION", f"Run {run_id} started; window: {window_label}; "
                            f"headless REST mode; db={'on' if db is not None else 'OFF (--no-db)'}; "
                            f"audit log {audit_log_file.name}")

    run_logger.start()

    # start() swallows its own errors; if the run row was not created, stop now.
    if db is not None and not getattr(run_logger, "_started", True):
        audit(log, "DB", "Could not create the scraper_runs row; aborting (database is required).",
              logging.ERROR)
        print("[DB] FATAL: could not write to scraper_runs. Is the table created and writable?")
        sys.exit(2)

    try:
        if not all([BASE_URL, TOKEN, USER_ID]):
            raise RuntimeError(
                "Check ROCKET_CHAT_BASE_URL, ROCKET_CHAT_AUTH_TOKEN and "
                "ROCKET_CHAT_USER_ID in your .env file."
            )

        try:
            channels = get_enabled_channels()
            settings = load_settings()
        except (ImportError, ValueError) as error:
            raise RuntimeError(f"Invalid channel configuration: {error}") from error

        if not channels:
            raise RuntimeError(
                "No enabled channels found in monitor_targets (rocketchat/channel). "
                "Enable at least one channel (Channels page or enabled=true)."
            )

        page_size = min(int(settings["PAGE_SIZE"]), MAX_PAGE_SIZE)
        pause = float(settings["PAUSE_SECONDS"])
        download_images = bool(settings["DOWNLOAD_IMAGES"]) and not args.no_images

        audit(log, "CONFIG", f"{len(channels)} enabled channel(s) from {CHANNEL_FILE}; "
                             f"workspace {BASE_URL}; images={'on' if download_images else 'off'}; "
                             f"page_size={page_size}")
        run_logger.set_targets_loaded(len(channels))

        headers = {"X-Auth-Token": TOKEN, "X-User-Id": USER_ID}

        user_cache = {}
        seen_ids = set()
        output_channels = []
        report_rows = []
        image_download_records = []

        total_fetched = total_inserted = total_dupes = 0
        fatal = None

        with requests.Session() as session:
            session.headers.update(headers)

            for channel in channels:
                name = channel.get("name") or ""
                room_id = channel["channel_id"]

                audit(log, "COLLECTION", f"Collecting channel {name} ({room_id})")

                result = {
                    "channel_name": name,
                    "http_status": None,
                    "messages_collected": 0,
                    "duplicates": 0,
                    "result": "PENDING",
                    "error_type": None,
                }

                try:
                    raw_messages, status, outcome = _fetch_history(
                        session, room_id, page_size, pause, oldest
                    )
                    result["http_status"] = status

                    if outcome == "UNAUTHORIZED":
                        result["result"] = "UNAUTHORIZED"
                        result["error_type"] = "Invalid or expired token; stopping."
                        report_rows.append(result)
                        fatal = "Rocket.Chat rejected the credentials (HTTP 401)."
                        run_logger.log_error(fatal)
                        log.error(f"[API] {fatal}")
                        run_logger.set_targets_processed(len(report_rows))
                        break

                    if outcome == "ACCESS_DENIED":
                        result["result"] = "ACCESS_DENIED"
                        result["error_type"] = "Account has no access to this channel."
                        report_rows.append(result)
                        run_logger.log_error(f"Access denied to channel {name} (HTTP 403)")
                        log.warning(f"[API] Access denied to channel {name} (HTTP 403)")
                        run_logger.set_targets_processed(len(report_rows))
                        continue

                    if outcome == "API_ERROR":
                        result["result"] = "API_ERROR"
                        result["error_type"] = "API returned success=false"
                        report_rows.append(result)
                        run_logger.log_error(f"API error for channel {name}")
                        log.error(f"[API] API returned success=false for channel {name}")
                        run_logger.set_targets_processed(len(report_rows))
                        continue

                    # ---- window filter (client-side safety net) ---------------
                    if window_start is not None:
                        in_window = []
                        for message in raw_messages:
                            ts = parse_ts(message.get("ts"))
                            if ts is None or ts >= window_start:
                                in_window.append(message)
                        outside = len(raw_messages) - len(in_window)
                        if outside:
                            audit(log, "FILTER", f"{name}: dropped {outside} message(s) older than window")
                        raw_messages = in_window

                    # ---- dedup 1: repeats inside this run (paging overlap) ----
                    unique = []
                    for message in raw_messages:
                        mid = message.get("_id")
                        if not mid or mid in seen_ids:
                            continue
                        seen_ids.add(mid)
                        unique.append(message)

                    # ---- dedup 2: messages already stored in the DB -----------
                    db_failed = False
                    known = set()
                    if db is not None and unique:
                        try:
                            known = db.existing_ids([m["_id"] for m in unique])
                        except Exception as db_exc:  # noqa: BLE001
                            db_failed = True
                            log.exception(f"[DB] Dedup lookup failed for {name}")
                            run_logger.log_error(f"Database dedup lookup failed for {name}",
                                                 run_logger.map_exception(db_exc))

                    fresh = [m for m in unique if m["_id"] not in known]
                    channel_dupes = len(raw_messages) - len(fresh)
                    audit(log, "DEDUP", f"{name}: fetched {len(raw_messages)}, "
                                        f"{len(fresh)} new, {channel_dupes} duplicate(s) skipped")

                    # ---- build clean messages (only new ones) -------------------
                    clean_messages = []

                    for message in fresh:
                        sender = message.get("u") or {}
                        sender_id = sender.get("_id")

                        person = get_user_details(session, sender_id, user_cache)
                        if person is None and sender:
                            person = {
                                "user_id": sender_id,
                                "name": sender.get("name"),
                                "username": sender.get("username"),
                                "profile_chat_url": user_chat_link(sender.get("username")),
                            }
                            person = {k: v for k, v in person.items() if v is not None}

                        media = extract_media(message, BASE_URL)
                        message_id = message.get("_id", "unknown")

                        if download_images:
                            for index, attachment in enumerate(media, start=1):
                                download_result = download_attachment(
                                    session=session,
                                    attachment=attachment,
                                    base_url=BASE_URL,
                                    channel_name=name,
                                    message_id=message_id,
                                    attachment_number=index,
                                )
                                attachment.update(download_result)

                                image_download_records.append({
                                    "channel_name": name,
                                    "message_id": message_id,
                                    "file_name": attachment.get("file_name"),
                                    "original_url": attachment.get("file_url"),
                                    "download_status": download_result.get("download_status"),
                                    "local_path": download_result.get("local_path"),
                                    "file_size_bytes": download_result.get("file_size_bytes"),
                                })

                                if attachment.get("type") == "image":
                                    audit(log, "MEDIA",
                                          f"{attachment.get('file_name')} -> "
                                          f"{download_result.get('download_status')}")

                        clean_messages.append({
                            "message_id": message_id,
                            "text": message.get("msg", ""),
                            "timestamp": message.get("ts"),
                            "message_type": message.get("t"),
                            "channel_id": room_id,
                            "channel_name": name,
                            "channel_url": channel_link(room_id, name),
                            "person": person,
                            "attachments": media,
                            "research": {
                                "topic": None,
                                "relevance": "pending_review",
                                "verification_status": "unverified",
                            },
                        })

                    # ---- save to DB ----------------------------------------------
                    inserted = skipped = 0
                    if db is not None and clean_messages and not db_failed:
                        try:
                            inserted, skipped = db.save_messages(name, room_id, clean_messages, run_id)
                            audit(log, "DB", f"{name}: {inserted} inserted, {skipped} already stored")
                        except Exception as db_exc:  # noqa: BLE001
                            db_failed = True
                            log.exception(f"[DB] Saving channel {name} failed")
                            run_logger.log_error(f"Database save failed for {name}",
                                                 run_logger.map_exception(db_exc))

                    total_fetched += len(raw_messages)
                    total_inserted += inserted
                    total_dupes += channel_dupes + skipped

                    output_channels.append({
                        "channel_name": name,
                        "channel_id": room_id,
                        "channel_url": channel_link(room_id, name),
                        "message_count": len(clean_messages),
                        "messages": clean_messages,
                    })

                    result["messages_collected"] = len(clean_messages)
                    result["duplicates"] = channel_dupes + skipped
                    if db_failed:
                        result["result"] = "DB_ERROR"
                        result["error_type"] = "Messages fetched but not saved to the database."
                    else:
                        result["result"] = "SUCCESS"
                    audit(log, "COLLECTION", f"{name}: {len(clean_messages)} new messages collected")

                except requests.RequestException as error:
                    result["result"] = "REQUEST_ERROR"
                    result["error_type"] = type(error).__name__
                    log.error(f"[API] Request error on channel {name}: {type(error).__name__}: {error}")
                    run_logger.log_error(f"Request error on channel {name}", run_logger.map_exception(error))

                except ValueError:
                    result["result"] = "INVALID_JSON"
                    result["error_type"] = "Invalid JSON returned by the API"
                    log.error(f"[API] Invalid JSON returned for channel {name}")
                    run_logger.log_error(f"Invalid JSON returned for channel {name}")

                except Exception as error:  # noqa: BLE001
                    # One broken channel must not kill the whole run.
                    result["result"] = "ERROR"
                    result["error_type"] = f"{type(error).__name__}: {error}"
                    log.exception(f"[EXECUTION] Unexpected error on channel {name}")
                    run_logger.log_error(f"Unexpected error on channel {name}", run_logger.map_exception(error))

                report_rows.append(result)
                run_logger.set_targets_processed(len(report_rows))
                run_logger.set_items_processed(total_fetched)
                run_logger.set_items_saved(total_inserted)
                run_logger.set_duplicates(total_dupes)
                time.sleep(pause)

        # ---- verify the data really is in the DB -------------------------
        if db is not None:
            try:
                stored = _count_rows_for_run(run_logger.engine, run_id)
                audit(log, "DB", f"Verification: {stored} row(s) in rocketchat_messages for run {run_id} "
                                 f"(inserted reported: {total_inserted})")
                if stored != total_inserted:
                    msg = (f"DB verification mismatch: {stored} rows stored for this run, "
                           f"{total_inserted} reported inserted.")
                    log.warning(f"[DB] {msg}")
                    run_logger.log_error(msg)
            except Exception as verify_exc:  # noqa: BLE001
                log.exception("[DB] Post-run verification failed")
                run_logger.log_error("Post-run DB verification failed", run_logger.map_exception(verify_exc))

        # ---- reports ----------------------------------------------------
        collected_at = datetime.now(timezone.utc).isoformat()
        successful = sum(row["result"] == "SUCCESS" for row in report_rows)
        db_errors = sum(row["result"] == "DB_ERROR" for row in report_rows)
        total_messages = sum(c["message_count"] for c in output_channels)
        total_attachments = sum(
            len(m["attachments"]) for c in output_channels for m in c["messages"]
        )
        total_downloaded = sum(
            item.get("download_status") == "DOWNLOADED" for item in image_download_records
        )

        suffix = "" if args.full else f"_last{args.hours}h"
        out_file = OUTPUT_FILE.replace(".json", f"{suffix}.json")

        # per-run snapshot
        save_json(out_file, {
            "schema_version": "2.1",
            "source": "Rocket.Chat REST API",
            "run_id": str(run_id),
            "collected_at": collected_at,
            "collection_type": window_label,
            "channels_tested": len(report_rows),
            "successful_channels": successful,
            "message_count": total_messages,
            "attachment_records": total_attachments,
            "downloaded_images": total_downloaded,
            "channels": output_channels,
        })

        # monthly cumulative JSON (deduped by message_id)
        all_new = [m for c in output_channels for m in c["messages"]]
        added_monthly, monthly_total = merge_monthly_json(
            monthly_json_file, all_new, run_id, collected_at
        )
        audit(log, "OUTPUT", f"Monthly JSON {os.path.basename(monthly_json_file)}: "
                             f"+{added_monthly} (total {monthly_total})")

        save_json(REPORT_FILE, {
            "schema_version": "1.1",
            "run_id": str(run_id),
            "collected_at": collected_at,
            "channels_tested": len(report_rows),
            "successful_channels": successful,
            "results": report_rows,
        })

        save_json(SUMMARY_FILE, {
            "schema_version": "2.1",
            "source": "Rocket.Chat REST API",
            "run_id": str(run_id),
            "collected_at": collected_at,
            "window": window_label,
            "inventory_file": CHANNEL_FILE,
            "output_file": os.path.basename(out_file),
            "monthly_output_file": os.path.basename(monthly_json_file),
            "report_file": os.path.basename(REPORT_FILE),
            "audit_log_file": str(audit_log_file.relative_to(BASE_DIR)),
            "channel_log_file": str(channel_log_file.relative_to(BASE_DIR)),
            "channels_tested": len(report_rows),
            "successful_channels": successful,
            "messages_fetched": total_fetched,
            "messages_new": total_messages,
            "messages_inserted": total_inserted,
            "duplicates_skipped": total_dupes,
            "attachment_records": total_attachments,
            "downloaded_images": total_downloaded,
        })

        save_image_report(image_download_records)
        write_channel_log(channel_log_file, output_channels, report_rows,
                          collected_at, run_id, window_label)

        audit(log, "OUTPUT", f"Wrote {out_file}, {REPORT_FILE}, {SUMMARY_FILE}, {channel_log_file}")
        audit(log, "PERFORMANCE",
              f"{len(report_rows)} channels, fetched {total_fetched}, inserted {total_inserted}, "
              f"duplicates {total_dupes}, {total_downloaded} images in {time.time() - started:.1f}s")

        # ---- finish run -------------------------------------------------
        failed_channels = len(report_rows) - successful

        if fatal and successful == 0:
            run_logger.finish_failed(fatal)
            audit(log, "EXECUTION", f"Run {run_id} FAILED: {fatal}", logging.ERROR)
            sys.exit(1)
        elif fatal or failed_channels:
            run_logger.finish_partial_success(
                items_processed=total_fetched,
                items_saved=total_inserted,
                duplicates=total_dupes,
                status_message=f"{successful}/{len(report_rows)} channels collected; "
                               f"{failed_channels} failed.",
            )
            audit(log, "EXECUTION", f"Run {run_id} PARTIAL: {failed_channels} channel(s) failed",
                  logging.WARNING)
        else:
            run_logger.finish_success(
                items_processed=total_fetched,
                items_saved=total_inserted,
                duplicates=total_dupes,
                status_message=(f"{window_label}: fetched {total_fetched}, inserted {total_inserted}, "
                                f"duplicates skipped {total_dupes}, {successful} channels."),
            )
            audit(log, "EXECUTION", f"Run {run_id} SUCCESS")

        print("\nCollection complete.")
        print("Window:", window_label)
        print("Channels tested:", len(report_rows), "| successful:", successful)
        print("Fetched:", total_fetched, "| new:", total_messages,
              "| inserted:", total_inserted, "| duplicates skipped:", total_dupes)
        print("Attachment records:", total_attachments, "| images downloaded:", total_downloaded)
        print("Monthly JSON:", monthly_json_file)
        print("Logs:", audit_log_file)

        # Messages that could not be saved to the DB must not look like a clean run to a scheduler.
        if db_errors:
            print(f"[DB] {db_errors} channel(s) were NOT saved to the database. Re-run to retry them.")
            sys.exit(1)

    except SystemExit:
        raise
    except KeyboardInterrupt:
        run_logger.finish_failed("Run interrupted by user.")
        sys.exit(130)
    except Exception as error:  # noqa: BLE001
        log.exception("[EXECUTION] Run stopped because of an error")
        run_logger.finish_failed(error)
        sys.exit(1)


if __name__ == "__main__":
    main()