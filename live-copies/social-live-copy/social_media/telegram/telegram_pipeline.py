"""
telegram/telegram_pipeline.py

Telegram scraper integrated with PostgreSQL.

=====================================================================
WHAT CHANGED VS THE OLD VERSION (local DemoDB schema -> server schema)
=====================================================================

The server's `telegram_posts` table is a SMALLER, RENAMED subset of the
old local schema:

    server column      <- old local column
    ----------------------------------------------
    id                  (unchanged, BIGSERIAL PK)
    channel_id           channel_id
    channel_name         channel_name
    message_id           message_id        (stays BIGINT, unchanged)
    post_url             post_url
    text                  text
    language              language
    views                 views
    forwards              forwards
    media_link            media_link
    external_link         external_link
    posted_at             created_at_utc    (renamed)
    scraped_at            scraped_at

Columns that exist locally but do NOT exist on the server table, and are
therefore no longer inserted by this pipeline:
    platform, created_at_ist, display_time, content_language_confidence,
    telegram_post_url (redundant with post_url), media (jsonb), urls
    (array), aggression_detected, entities, aggression_score,
    violence_score, credibility_score, translated_text, detected_language

This is done as a MAPPING change at the DB-write layer, not a change to
the scraping logic. The scraper still walks every Telegram message and
extracts everything it can (text, views, forwards, media, urls, language,
etc.) exactly like before -- that extraction code is untouched. The only
thing that changed is the last step: which fields get packed into the
tuple that's sent to Postgres, and the column list in the INSERT
statement. That's the right place to do it, for two reasons:

  1. If the enrichment fields (aggression_score, translated_text, ...)
     get added back to the server schema later (e.g. a separate NLP
     enrichment job populates them after the fact), you don't have to
     touch the scraping code again -- just extend the mapping function.
  2. It keeps `_scrape_channel` reusable if you ever need the richer
     local record again (e.g. for the JSON debug dump this script still
     writes), instead of throwing that data away at extraction time.

So: yes, only the fields listed in SERVER_COLUMNS / _map_to_server_row()
below are inserted into telegram_posts. Everything else computed in
`_scrape_channel` is kept in the in-memory record / JSON dump only.

One thing you need on the DB side for this to work correctly:

  `ON CONFLICT DO NOTHING` needs a real unique constraint to have
  anything to conflict on, otherwise duplicate rows will just pile up
  silently every run. message_id stays BIGINT (matching the original
  local schema -- not cast to text), so make sure the server column is
  BIGINT too and add the constraint if it isn't there already:

      ALTER TABLE telegram_posts
      ALTER COLUMN message_id TYPE BIGINT USING message_id::bigint;

      ALTER TABLE telegram_posts
      ADD CONSTRAINT uq_telegram_posts_channel_message
      UNIQUE (channel_id, message_id);

  This script's UPSERT_SQL targets that constraint explicitly
  (`ON CONFLICT (channel_id, message_id) DO NOTHING`) rather than a
  bare `ON CONFLICT DO NOTHING`, so it will fail loudly instead of
  silently duplicating if the constraint is missing -- better to find
  out at insert time than to find dupes later.

Everything else (Telethon scraping, channel batching/rotation across
cycles, APScheduler wiring, dedup-against-DB, logging, pipeline run
tracking) is unchanged from the local version.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import traceback

from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

import psycopg2
from psycopg2.extras import execute_values

from apscheduler.schedulers.blocking import BlockingScheduler


# ============================================================
# PATHS
# ============================================================

_HERE = Path(__file__).resolve().parent

CONFIG_FILE = _HERE / "config" / "config.json"

SESSION_NAME = str(_HERE / "session")

LOGS_DIR = _HERE / "logs"
LOGS_DIR.mkdir(parents=True, exist_ok=True)


# ============================================================
# CHANNEL BATCHING (config-driven, same behavior as the
# standalone Telegram-scraping.py script)
# ============================================================
#
# telegram_settings in config.json supports:
#   "channel_batch_size"  -> channels per batch (default: all channels,
#                             i.e. batching disabled, matches old behavior)
#   "batches_per_cycle"   -> how many batches to run per invocation of
#                             run() / per scheduler cycle (default: 1)
#   "batch_state_file"    -> where the rotation cursor is persisted so a
#                             restart doesn't reset back to batch 1
#                             (default: "batch_state.json" next to this file)


def _chunked(sequence, size):
    for i in range(0, len(sequence), size):
        yield sequence[i:i + size]


def _load_batch_cursor(batch_state_path, log):
    if os.path.exists(batch_state_path):
        try:
            with open(batch_state_path, "r", encoding="utf-8") as f:
                state = json.load(f)
            return state.get("next_batch_index", 0)
        except Exception:
            log.error(
                "[Telegram] Failed to read batch state file %s. Starting from batch 1.",
                batch_state_path,
            )
            return 0
    return 0


def _save_batch_cursor(batch_state_path, next_batch_index, log):
    try:
        with open(batch_state_path, "w", encoding="utf-8") as f:
            json.dump({"next_batch_index": next_batch_index}, f)
    except Exception:
        log.error(
            "[Telegram] Failed to write batch state file %s",
            batch_state_path,
            exc_info=True,
        )


# ============================================================
# POSTGRES CONNECTION (server DB)
# ============================================================
# Pulled from environment variables so the SAME script can point at the
# local DemoDB during development and the server's main DB in
# production, just by changing env vars -- never hardcode server
# credentials in source control. Defaults below match the old local
# DemoDB purely as a dev convenience.
#
# If PG_HOST etc. are already exported into the process environment
# (systemd EnvironmentFile=, Docker env_file:, a shell profile, ...),
# the load_dotenv() call below is a harmless no-op -- os.environ already
# has them and load_dotenv() never overrides existing env vars by
# default. It's only needed if a literal ".env" file next to this
# script is the sole source of these values and nothing else parses it
# first.

try:
    from dotenv import load_dotenv
    load_dotenv(_HERE / ".env")
except ImportError:
    # python-dotenv not installed -- fine as long as PG_HOST etc. are
    # already set in the environment some other way (pip install
    # python-dotenv if you actually need the .env file parsed here).
    pass

POSTGRES_HOST   = os.environ.get("DB_HOST", "localhost")
POSTGRES_PORT   = int(os.environ.get("DB_PORT", "5432"))
POSTGRES_DB     = os.environ.get("DB_NAME", "DemoDB")
POSTGRES_USER   = os.environ.get("DB_USER", "postgres")
POSTGRES_PASS   = os.environ.get("DB_PASSWORD", "")
POSTGRES_SCHEMA = os.environ.get("DB_SCHEMA", "public")


# ============================================================
# SERVER TABLE INSERT QUERY  (matches the NEW reduced schema)
# ============================================================
# Column order here must match _map_to_server_row() exactly.

SERVER_COLUMNS = (
    "channel_id",
    "channel_name",
    "message_id",
    "post_url",
    "text",
    "language",
    "views",
    "forwards",
    "media_link",
    "external_link",
    "posted_at",
    "scraped_at",
)

UPSERT_SQL = """
INSERT INTO telegram_posts
(
    channel_id,
    channel_name,
    message_id,
    post_url,
    text,
    language,
    views,
    forwards,
    media_link,
    external_link,
    posted_at,
    scraped_at
)
VALUES %s
ON CONFLICT (channel_id, message_id) DO NOTHING;
"""


# ============================================================
# HELPERS
# ============================================================


def _safe_get(
    channel,
    message,
    field_name,
    getter,
    default,
    log
):
    """
    Safely access Telethon message fields.
    """

    try:
        return getter()

    except Exception:

        log.error(
            "[Telegram] FIELD ERROR channel=%s message=%s field=%s",
            channel,
            getattr(message, "id", "unknown"),
            field_name
        )

        return default


def _detect_language(text, log):

    if not text:
        return "unknown", 0.0

    try:

        cleaned = re.sub(
            r"https?://\S+",
            "",
            text
        ).strip()

        if len(cleaned) < 3:
            return "unknown", 0.0

        from langdetect import detect_langs

        result = detect_langs(cleaned)

        if result:

            return (
                result[0].lang,
                float(result[0].prob)
            )

    except Exception:

        log.debug(
            "[Telegram] Language detection failed",
            exc_info=True
        )

    return "unknown", 0.0


def _extract_external_links(text):

    if not text:
        return []

    urls = []

    for url in re.findall(
        r"https?://\S+",
        text
    ):

        url = url.rstrip(
            ".,);"
        )

        if "t.me/" not in url:

            urls.append(url)

    return urls


def _extract_media(message, telegram_url):

    media = {}

    try:

        if message.photo:

            media = {
                "type": "photo",
                "url": telegram_url
            }

        elif message.document:

            media = {
                "type": "document",
                "url": telegram_url
            }

    except Exception:

        pass

    return media


def _map_to_server_row(record):
    """
    THIS is the mapping step. It picks the subset of fields the server's
    telegram_posts table actually has, renames created_at_utc -> posted_at
    (record["posted_at"] already holds that value -- see _scrape_channel),
    and casts message_id to str/int as required by the server column
    types. Order must match SERVER_COLUMNS / UPSERT_SQL.

    Everything not referenced here (platform, created_at_ist,
    display_time, content_language_confidence, telegram_post_url, media,
    urls, aggression/violence/credibility scores, translated_text,
    detected_language, entities) is simply not sent to the DB. It still
    exists in `record` for the JSON debug dump if you want it.
    """

    return (
        record["channel_id"],

        record["channel_name"],

        record["message_id"],               # kept as-is: BIGINT, not cast to str

        record["post_url"],

        record["text"],

        record["language"],

        record["views"],

        record["forwards"],

        record["media_link"],

        record["external_link"],

        record["posted_at"],                # this IS created_at_utc, just renamed

        record["scraped_at"],
    )


# ============================================================
# TELEGRAM SCRAPER CORE
# ============================================================


async def _scrape_channel(
    client,
    channel,
    tg_settings,
    start_date,
    existing_ids,
    log
):

    new_records = []

    log.info(
        "[Telegram] Scraping channel: %s",
        channel
    )

    try:

        # Get channel id

        try:

            entity = await client.get_entity(channel)

            channel_id = str(
                getattr(
                    entity,
                    "id",
                    channel
                )
            )

        except Exception:

            channel_id = channel

        async for message in client.iter_messages(
            channel,
            limit=tg_settings["message_limit"]
        ):

            try:

                msg_date = message.date

                # Convert to UTC

                if msg_date.tzinfo is None:

                    utc_time = msg_date.replace(
                        tzinfo=timezone.utc
                    )

                else:

                    utc_time = msg_date.astimezone(
                        timezone.utc
                    )

                # Stop older messages

                if utc_time.replace(
                    tzinfo=None
                ) < start_date:

                    break

                # Dedup key: channel_id + message_id, matching the
                # (channel_id, message_id) unique constraint used for
                # ON CONFLICT on the server table.
                unique_id = (
                    f"{channel_id}_{message.id}"
                )

                if unique_id in existing_ids:

                    continue

                existing_ids.add(
                    unique_id
                )

                telegram_url = (
                    f"https://t.me/{channel}/{message.id}"
                )

                # Text

                text = _safe_get(
                    channel,
                    message,
                    "text",
                    lambda: message.text,
                    None,
                    log
                )

                if text:

                    text = text.strip()

                # Language

                language, confidence = (
                    _detect_language(
                        text,
                        log
                    )
                )

                # Engagement

                views = _safe_get(
                    channel,
                    message,
                    "views",
                    lambda: message.views,
                    None,
                    log
                )

                forwards = _safe_get(
                    channel,
                    message,
                    "forwards",
                    lambda: message.forwards,
                    None,
                    log
                )

                # Media

                media = _extract_media(
                    message,
                    telegram_url
                )

                media_link = None

                if media:

                    media_link = telegram_url

                # URLs

                urls = _extract_external_links(
                    text
                )

                external_link = (
                    urls[0]
                    if urls
                    else None
                )

                scraped_at = datetime.now(
                    timezone.utc
                )

                # NOTE: this record dict intentionally still carries the
                # full set of fields (platform, display_time, media,
                # urls, content_language_confidence, ...) even though
                # only a subset gets written to the server DB. That
                # narrowing happens in _map_to_server_row(), not here --
                # see the module docstring for why.
                record = {

                    "platform":
                        "telegram",

                    "channel":
                        channel,

                    "message_id":
                        message.id,

                    "created_at_utc":
                        utc_time.isoformat(),

                    "display_time":
                        utc_time.strftime(
                            "%Y-%m-%d %H:%M:%S UTC"
                        ),

                    "scraped_at":
                        scraped_at.isoformat(),

                    "language":
                        language,

                    "content_language_confidence":
                        confidence,

                    "telegram_post_url":
                        telegram_url,

                    "text":
                        text,

                    "views":
                        int(views)
                        if views is not None
                        else None,

                    "forwards":
                        int(forwards)
                        if forwards is not None
                        else None,

                    "media":
                        media,

                    "urls":
                        urls,

                    "channel_id":
                        channel_id,

                    "channel_name":
                        channel,

                    "post_url":
                        telegram_url,

                    "media_link":
                        media_link,

                    "external_link":
                        external_link,

                    # posted_at == created_at_utc; this is the value
                    # that gets written into the server's `posted_at`
                    # column.
                    "posted_at":
                        utc_time.isoformat()

                }

                new_records.append(
                    record
                )

                log.info(
                    "[Telegram] NEW message %s from %s",
                    message.id,
                    channel
                )

            except Exception:

                log.error(
                    "[Telegram] Message processing failed",
                    exc_info=True
                )

    except Exception:

        log.error(
            "[Telegram] Channel scraping failed %s",
            channel,
            exc_info=True
        )

    log.info(
        "[Telegram] %s -> %d messages",
        channel,
        len(new_records)
    )

    return new_records


async def _run_all_channels(
    config,
    existing_ids,
    log,
    channel_id_map=None,
):

    from telethon import TelegramClient

    tg = config["telegram_settings"]

    channels = []

    for item in config.get(
        "channels",
        []
    ):

        if isinstance(
            item,
            dict
        ):

            if item.get(
                "enabled",
                True
            ):

                channel = (
                    item.get("channel_id")
                    or item.get("name")
                    or item.get("handle")
                )

                if channel:

                    channels.append(
                        str(channel).strip()
                    )

        elif isinstance(
            item,
            str
        ):

            channels.append(
                item.strip()
            )

    # ------------------------------------------------------------
    # BATCH SELECTION
    # ------------------------------------------------------------
    # Splits the enabled channel list into fixed-size batches and only
    # scrapes `batches_per_cycle` of them this run, resuming from wherever
    # the rotation cursor left off (persisted to disk). With 37 channels
    # and channel_batch_size=30, run 1 scrapes channels 1-30, run 2
    # scrapes 31-37 + wraps to 1-23, and so on, instead of hammering
    # every channel every single run.

    channel_batch_size = tg.get("channel_batch_size", len(channels)) or len(channels)
    if not isinstance(channel_batch_size, int) or channel_batch_size <= 0:
        channel_batch_size = len(channels)

    batches_per_cycle = tg.get("batches_per_cycle", 1)
    if not isinstance(batches_per_cycle, int) or batches_per_cycle <= 0:
        batches_per_cycle = 1

    batch_state_file = tg.get("batch_state_file", "batch_state.json")
    batch_state_path = (
        batch_state_file
        if os.path.isabs(batch_state_file)
        else str(_HERE / batch_state_file)
    )

    all_batches = list(_chunked(channels, channel_batch_size)) if channels else []
    total_batches = len(all_batches)

    batch_info = {
        "total_batches": total_batches,
        "batch_size": channel_batch_size,
        "batches_run": [],
        "channels_run": 0,
    }

    cursor = _load_batch_cursor(batch_state_path, log) % total_batches if total_batches else 0
    batches_to_run = min(batches_per_cycle, total_batches)

    selected_batches = []
    pointer = cursor

    for _ in range(batches_to_run):
        selected_batches.append((pointer + 1, all_batches[pointer]))  # 1-indexed for logging
        pointer = (pointer + 1) % total_batches

    log.info(
        "[Telegram] This cycle will scrape %d of %d total channel batches (starting at batch %d)",
        batches_to_run,
        total_batches,
        cursor + 1,
    )

    selected_channels = []

    for batch_index, batch in selected_batches:

        log.info(
            "[Telegram] Scraping channel batch %d/%d (%d channels): %s",
            batch_index,
            total_batches,
            len(batch),
            ", ".join(batch),
        )

        batch_info["batches_run"].append(batch_index)
        selected_channels.extend(batch)

    batch_info["channels_run"] = len(selected_channels)

    api_id = tg["api_id"]

    api_hash = tg["api_hash"]

    end_date = datetime.utcnow()

    start_date = (
        end_date -
        timedelta(
            days=tg["history_days"]
        )
    )

    channel_id_map = channel_id_map or {}
    all_records = []
    used_fallback = False

    client = TelegramClient(
        SESSION_NAME,
        api_id,
        api_hash
    )

    authorized = False
    try:
        await client.connect()
        authorized = await client.is_user_authorized()
        if not authorized:
            log.warning(
                "[Telegram] Telethon session is not authorized/expired — failing over automatically to web_fallback (t.me/s/)."
            )
    except Exception as exc:
        log.warning(
            "[Telegram] Telethon connection/session check failed (%s: %s) — failing over automatically to web_fallback (t.me/s/).",
            type(exc).__name__,
            exc,
        )

    if authorized:
        log.info(
            "[Telegram] Client connected"
        )
        try:
            for channel in selected_channels:
                records = await _scrape_channel(
                    client,
                    channel,
                    tg,
                    start_date,
                    existing_ids,
                    log
                )
                all_records.extend(
                    records
                )
        finally:
            await client.disconnect()
            log.info(
                "[Telegram] Client disconnected"
            )
    else:
        try:
            await client.disconnect()
        except Exception:
            pass
        used_fallback = True
        all_records.extend(
            _scrape_channels_via_web_fallback(
                selected_channels,
                tg,
                start_date,
                existing_ids,
                channel_id_map,
                log,
            )
        )

    batch_info["mode"] = "web_fallback" if used_fallback else "telethon"

    # Persist rotation progress for next cycle regardless of per-channel
    # failures above, so a bad channel can't get the rotation stuck
    # retrying the same batch forever.
    if total_batches:
        _save_batch_cursor(batch_state_path, pointer, log)
        log.info(
            "[Telegram] Next cycle will resume at batch %d/%d",
            pointer + 1,
            total_batches,
        )

    return all_records, batch_info


# ============================================================
# DATABASE HELPERS
# ============================================================


def _load_existing_ids(conn, log):
    """
    Load existing telegram messages to avoid duplicate inserts.

    Uses (channel_id, message_id) since that's the unique pair on the
    NEW server schema (there's no standalone `channel` handle column
    there anymore). message_id stays BIGINT, same as the local schema.
    """

    try:

        with conn.cursor() as cur:

            cur.execute(
                """
                SELECT channel_id, message_id
                FROM telegram_posts;
                """
            )

            rows = cur.fetchall()

        ids = {
            f"{row[0]}_{row[1]}"
            for row in rows
        }

        log.info(
            "[Telegram] Loaded %d existing IDs",
            len(ids)
        )

        return ids

    except Exception:

        log.warning(
            "[Telegram] Failed loading existing IDs",
            exc_info=True
        )

        conn.rollback()

        return set()


def _load_channel_id_map(conn, log):
    """Map normalized channel handle -> existing DB channel_id so fallback avoids duplicate keys."""
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT LOWER(channel_name), MAX(channel_id)
                FROM telegram_posts
                WHERE channel_name IS NOT NULL AND channel_id IS NOT NULL
                GROUP BY LOWER(channel_name);
                """
            )
            return {
                str(name).lstrip("@").strip(): str(cid)
                for name, cid in cur.fetchall()
                if name and cid
            }
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        return {}


def _scrape_channels_via_web_fallback(
    selected_channels,
    tg_settings,
    start_date,
    existing_ids,
    channel_id_map,
    log,
):
    """Fetch public channel posts via t.me/s/<channel> in exact telegram_pipeline record shape."""
    import web_fallback

    records = []
    history_hours = max(float(tg_settings.get("history_days", 1)) * 24.0, 24.0)
    limit = int(tg_settings.get("message_limit", 50) or 50)
    cutoff_utc = start_date.replace(tzinfo=timezone.utc) if start_date.tzinfo is None else start_date.astimezone(timezone.utc)

    for raw_chan in selected_channels:
        handle = web_fallback.normalize_channel_handle(raw_chan)
        if not handle:
            continue
        res = web_fallback.fetch_channel_posts(handle, limit=limit, hours=history_hours)
        if res["status"] != "OK":
            log.warning("[Telegram Fallback] Channel %s -> %s (%s)", handle, res["status"], res["error"])
            continue

        channel_id = (
            channel_id_map.get(handle.lower())
            or channel_id_map.get(raw_chan.lstrip("@").strip().lower())
            or handle
        )
        added_here = 0
        for post in res["posts"]:
            msg_id = post["message_id"]
            unique_id = f"{channel_id}_{msg_id}"
            if unique_id in existing_ids:
                continue
            posted_raw = post.get("posted_at")
            if not posted_raw:
                continue
            try:
                utc_time = datetime.fromisoformat(posted_raw.replace("Z", "+00:00"))
                if utc_time.tzinfo is None:
                    utc_time = utc_time.replace(tzinfo=timezone.utc)
                else:
                    utc_time = utc_time.astimezone(timezone.utc)
            except ValueError:
                continue
            if utc_time < cutoff_utc:
                continue

            existing_ids.add(unique_id)
            text = (post.get("text") or "").strip() or None
            language, confidence = _detect_language(text, log)
            scraped_at = datetime.now(timezone.utc)
            records.append({
                "platform": "telegram",
                "channel": handle,
                "message_id": msg_id,
                "created_at_utc": utc_time.isoformat(),
                "display_time": utc_time.strftime("%Y-%m-%d %H:%M:%S UTC"),
                "scraped_at": scraped_at.isoformat(),
                "language": language,
                "content_language_confidence": confidence,
                "telegram_post_url": post["telegram_post_url"],
                "text": text,
                "views": post.get("views"),
                "forwards": post.get("forwards"),
                "media": post.get("media") or {},
                "urls": post.get("urls") or [],
                "channel_id": channel_id,
                "channel_name": raw_chan.lstrip("@") if raw_chan else handle,
                "post_url": post["post_url"],
                "media_link": post.get("media_link"),
                "external_link": post.get("external_link"),
                "posted_at": utc_time.isoformat(),
            })
            added_here += 1

        log.info("[Telegram Fallback] Channel %s -> %d new message(s)", handle, added_here)
    return records


def _db_connect():
    """Open the PostgreSQL connection (TCP keepalives so an idle connection is not dropped mid-scrape)."""
    conn = psycopg2.connect(
        host=POSTGRES_HOST,
        port=POSTGRES_PORT,
        dbname=POSTGRES_DB,
        user=POSTGRES_USER,
        password=POSTGRES_PASS,
        keepalives=1,
        keepalives_idle=30,
        keepalives_interval=10,
        keepalives_count=5,
    )
    conn.autocommit = False
    with conn.cursor() as cur:
        cur.execute("SET search_path TO %s", (POSTGRES_SCHEMA,))
    conn.commit()
    return conn


def _ensure_conn(conn, log):
    """Return a live connection. The scrape can take many minutes with the connection idle, and the server
    (or a proxy in front of it) may have closed it by then; reconnect instead of losing the scraped records."""
    try:
        if conn is not None and not conn.closed:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
            conn.rollback()
            return conn
    except Exception:
        pass
    try:
        if conn is not None:
            conn.close()
    except Exception:
        pass
    log.warning("[Telegram] DB connection was lost during the scrape; reconnecting")
    return _db_connect()


def _insert_records(
    conn,
    records,
    log
):

    if not records:

        return 0

    rows = [
        _map_to_server_row(record)
        for record in records
    ]

    # Remove duplicates inside current batch (same channel_id+message_id
    # scraped twice in one run, e.g. overlapping batches).
    unique = {}

    for row in rows:

        key = (
            row[0],   # channel_id
            row[2]    # message_id
        )

        unique[key] = row

    rows = list(
        unique.values()
    )

    inserted = 0

    batch_size = 500

    for i in range(
        0,
        len(rows),
        batch_size
    ):

        batch = rows[
            i:i + batch_size
        ]

        with conn.cursor() as cur:

            execute_values(
                cur,
                UPSERT_SQL,
                batch
            )

        conn.commit()

        inserted += len(batch)

    log.info(
        "[Telegram] Inserted %d records",
        inserted
    )

    return inserted


# ============================================================
# JSON OUTPUT (unchanged -- keeps the FULL record, including the
# fields that don't get written to the server DB, useful for
# debugging / a future enrichment job)
# ============================================================


def _save_json_output(
    records,
    output_folder,
    log
):

    output_path = Path(
        output_folder
    )

    output_path.mkdir(
        parents=True,
        exist_ok=True
    )

    file_path = (
        output_path /
        "telegram_posts.json"
    )

    try:

        existing = []

        if file_path.exists():

            with open(
                file_path,
                "r",
                encoding="utf-8"
            ) as f:

                existing = json.load(f)

            if not isinstance(
                existing,
                list
            ):

                existing = []

        existing.extend(
            records
        )

        with open(
            file_path,
            "w",
            encoding="utf-8"
        ) as f:

            json.dump(
                existing,
                f,
                indent=2,
                ensure_ascii=False,
                default=str
            )

        log.info(
            "[Telegram] JSON updated %s",
            file_path
        )

    except Exception:

        log.error(
            "[Telegram] JSON save failed",
            exc_info=True
        )


# ============================================================
# MAIN ENTRY POINT
# ============================================================


def _output_dir():
    root = Path(__file__).resolve().parents[1]
    return str(root / "output" / "telegram")


# ============================================================
# MONITOR TARGETS (PostgreSQL public.monitor_targets) + CENTRAL RUN LOGGING
# ============================================================
# Channels and aggression keywords are read from monitor_targets (never from
# config.json). Credentials / telegram_settings / filters stay in config.json.

import sys as _sys

_SM_ROOT = str(Path(__file__).resolve().parents[1])
if _SM_ROOT not in _sys.path:
    _sys.path.append(_SM_ROOT)

from target_store import load_targets, load_target_rows

try:
    from central_logging.run_scope import central_run, report_run, current_run
except Exception:  # fail-open: scraper still runs without the package
    def central_run(*_a, **_k):
        return lambda fn: fn

    def report_run(*_a, **_k):
        return None

    def current_run():
        return None


def _load_channel_targets():
    """Channel dicts in the shape config.json["channels"] had before."""
    channels = []
    for row in load_target_rows("telegram", "channel"):
        channel = {
            "id": row["id"],
            "name": row["value"],
            "url": row["url"],
            "enabled": True,
        }
        if row["external_id"]:
            channel["channel_id"] = row["external_id"]
        channels.append(channel)
    return channels


def _load_aggression_keywords():
    return load_targets("telegram", "aggression_keyword")


def _with_central_log_handler(fn):
    """run() creates a propagate=False logger; mirror it into the central log too."""
    import functools

    @functools.wraps(fn)
    def wrapper(*a, **k):
        owner = handler = None
        try:
            central = current_run()
            if central is not None:
                lg = k.get("logger") if k.get("logger") is not None else (a[1] if len(a) > 1 else None)
                owner = lg or logging.getLogger("telegram_pipeline")
                # run() later sets propagate=False on this logger, so the root handler
                # added by central_run would miss it; a consecutive duplicate (when it
                # does propagate) is collapsed by the central logger's dedupe.
                handler = central.logging_handler()
                owner.addHandler(handler)
        except Exception:
            owner = handler = None
        try:
            return fn(*a, **k)
        finally:
            if owner is not None and handler is not None:
                try:
                    owner.removeHandler(handler)
                except Exception:
                    pass

    return wrapper


@central_run("telegram", "telegram_channel_monitor", target_type="CHANNEL")
@_with_central_log_handler
def run(
    output_folder,
    logger=None
):

    if logger is None:

        logger = logging.getLogger(
            "telegram_pipeline"
        )

        logger.setLevel(
            logging.INFO
        )

        if not logger.handlers:

            handler = RotatingFileHandler(

                LOGS_DIR /
                "telegram_pipeline.log",

                maxBytes=5 * 1024 * 1024,

                backupCount=5

            )

            formatter = logging.Formatter(
                "%(asctime)s | %(levelname)s | %(message)s"
            )
            handler.setFormatter(formatter)

            logger.addHandler(
                handler
            )

            if not any(
                isinstance(h, logging.StreamHandler)
                and not isinstance(h, RotatingFileHandler)
                for h in logger.handlers
            ):
                console_handler = logging.StreamHandler()
                console_handler.setFormatter(formatter)
                logger.addHandler(console_handler)

            logger.propagate = False

    audit_log_path = (LOGS_DIR / "telegram_pipeline.log").resolve()
    if not any(
        isinstance(handler, logging.FileHandler)
        and Path(handler.baseFilename).resolve() == audit_log_path
        for handler in logger.handlers
    ):
        audit_handler = RotatingFileHandler(
            audit_log_path,
            maxBytes=5 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        audit_handler.setFormatter(
            logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")
        )
        logger.addHandler(audit_handler)

    log = logger

    # Load config

    if not CONFIG_FILE.exists():

        log.error(
            "Telegram config missing %s",
            CONFIG_FILE
        )

        return

    with open(
        CONFIG_FILE,
        "r",
        encoding="utf-8"
    ) as f:

        config = json.load(f)

    # Monitoring targets come from PostgreSQL only (fails closed, no file fallback).
    config["channels"] = _load_channel_targets()
    config["aggression_keywords"] = _load_aggression_keywords()
    report_run(targets_loaded=len(config["channels"]))

    # Check session

    session_file = Path(
        SESSION_NAME + ".session"
    )

    if not session_file.exists():

        log.error(
            "Telegram session missing %s",
            session_file
        )

        return

    # Connect PostgreSQL (server DB)

    try:

        # Also sets search_path so all table references (telegram_posts,
        # telegram_pipeline_runs) resolve to the correct schema.
        conn = _db_connect()

        log.info(
            "[Telegram] Connected DB %s@%s schema=%s",
            POSTGRES_DB,
            POSTGRES_HOST,
            POSTGRES_SCHEMA,
        )

    except Exception:

        log.error(
            "[Telegram] DB connection failed",
            exc_info=True
        )

        return

    run_status = "SUCCESS"
    run_started_at = datetime.now(timezone.utc)
    rows_collected = 0
    rows_inserted = 0
    error_summary = None
    batch_info = {}

    try:

        existing_ids = _load_existing_ids(
            conn,
            log
        )

        channel_id_map = _load_channel_id_map(conn, log)

        records, batch_info = asyncio.run(

            _run_all_channels(

                config,

                existing_ids,

                log,

                channel_id_map=channel_id_map,

            )

        )

        rows_collected = len(records)

        log.info(

            "[Telegram] Scraped %d records",

            len(records)

        )

        if records:

            conn = _ensure_conn(conn, log)

            rows_inserted = _insert_records(

                conn,

                records,

                log

            )

        _save_json_output(

            records,

            output_folder,

            log

        )

    except Exception as exc:

        run_status = "FAILED"
        error_summary = str(exc)[:500]

        log.exception(
            "[Telegram] Pipeline failed"
        )

    finally:

        run_finished_at = datetime.now(timezone.utc)
        duration_seconds = (run_finished_at - run_started_at).total_seconds()

        try:
            conn = _ensure_conn(conn, log)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO telegram_pipeline_runs (
                        pipeline_name,
                        item_type,
                        status,
                        status_message,
                        started_at,
                        finished_at,
                        duration_seconds,
                        items_loaded,
                        items_processed,
                        rows_collected,
                        rows_inserted,
                        duplicates_skipped,
                        errors,
                        error_summary
                    )
                    VALUES (
                        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
                    )
                    """,
                    (
                        "telegram_pipeline",
                        "channel_scrape",
                        run_status,
                        (
                            f"Scraped {rows_collected}, inserted {rows_inserted} "
                            f"| batch(es) {batch_info.get('batches_run', [])} of "
                            f"{batch_info.get('total_batches', 0)} "
                            f"({batch_info.get('channels_run', 0)} channels)"
                        ),
                        run_started_at,
                        run_finished_at,
                        duration_seconds,
                        rows_collected,
                        rows_collected,
                        rows_collected,
                        rows_inserted,
                        max(rows_collected - rows_inserted, 0),
                        1 if run_status == "FAILED" else 0,
                        error_summary,
                    ),
                )
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            log.exception(
                "[Telegram] Failed to record pipeline run"
            )

        conn.close()

        report_run(
            status="failed" if run_status == "FAILED" else "success",
            targets_loaded=len(config["channels"]),
            targets_processed=batch_info.get("channels_run", 0),
            items_processed=rows_collected,
            items_saved=rows_inserted,
            duplicates=max(rows_collected - rows_inserted, 0),
            errors=1 if run_status == "FAILED" else 0,
            message=error_summary,
        )

        log.info(
            "[Telegram] Pipeline finished"
        )


# ============================================================
# APSCHEDULER WRAPPER
# ============================================================
# Runs `run()` on a fixed interval (telegram_settings -> crawl_interval_minutes),
# same recurring-job pattern as Telegram-scraping.py:
#
# - A single IntervalTrigger job is registered ONCE at startup and never
#   re-added from inside itself. Re-adding the job from within its own
#   callback is what causes a scheduler to silently die after a missed/
#   delayed run (a fresh trigger computed as already-due gets skipped
#   because max_instances=1 sees the current invocation as still running,
#   and nothing is left to schedule the next one after that).
# - next_run_time=now       -> fires immediately on startup.
# - coalesce=True           -> missed fires (e.g. machine asleep) collapse
#                              into a single run instead of firing once
#                              per missed interval.
# - misfire_grace_time=None -> an overdue fire is never skipped for being
#                              "too late"; it always still runs.
# - max_instances=1         -> two scrape cycles can never overlap.
#
# Each fire is exactly one call to run(), which itself only scrapes the
# next due batch of channels (see _run_all_channels' batch rotation).


def start_scraping(logger=None):

    log = logger or logging.getLogger("telegram_pipeline")

    cycle_start = datetime.now(timezone.utc)
    log.info("[Telegram] ==================================")
    log.info("[Telegram] STARTING NEW SCRAPE CYCLE at %s", cycle_start.isoformat())
    log.info("[Telegram] ==================================")

    try:
        run(_output_dir(), logger=log)
    except Exception:
        log.error("[Telegram] SCRAPE CYCLE FAILED")
        log.error(traceback.format_exc())

    cycle_end = datetime.now(timezone.utc)
    duration = cycle_end - cycle_start

    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        interval_minutes = json.load(f)["telegram_settings"].get("crawl_interval_minutes", 30)

    configured_interval = timedelta(minutes=interval_minutes)

    if duration >= configured_interval:
        log.warning(
            "[Telegram] Scrape cycle took %s, longer than the configured "
            "crawl_interval_minutes (%s min). The next cycle will start "
            "as soon as this one ends; consider raising crawl_interval_minutes "
            "in config.json.",
            duration,
            interval_minutes,
        )
    else:
        log.info(
            "[Telegram] Scrape cycle took %s (within the configured %s min interval)",
            duration,
            interval_minutes,
        )


# ============================================================
# STANDALONE EXECUTION
# ============================================================


if __name__ == "__main__":

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
    )

    main_logger = logging.getLogger("telegram_pipeline")

    if not CONFIG_FILE.exists():
        main_logger.error("[Telegram] Config missing %s -- cannot start scheduler", CONFIG_FILE)
        raise SystemExit(1)

    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        _cfg = json.load(f)

    _tg = _cfg["telegram_settings"]
    _channels_count = len(_load_channel_targets())
    _batch_size = _tg.get("channel_batch_size", _channels_count) or _channels_count
    _batches_per_cycle = _tg.get("batches_per_cycle", 1)
    _total_batches = math.ceil(_channels_count / _batch_size) if _batch_size else 0

    main_logger.info("[Telegram] ==================================")
    main_logger.info("[Telegram] APScheduler starting")
    main_logger.info(
        "[Telegram] Crawler will run on a fixed schedule every %s minutes",
        _tg.get("crawl_interval_minutes", 30),
    )
    main_logger.info(
        "[Telegram] Each cycle scrapes %s of %s channel batch(es) (batch size = %s channels, %s channels total)",
        _batches_per_cycle,
        _total_batches,
        _batch_size,
        _channels_count,
    )
    main_logger.info("[Telegram] ==================================")

    scheduler = BlockingScheduler()

    try:
        scheduler.add_job(
            start_scraping,
            trigger="interval",
            minutes=_tg.get("crawl_interval_minutes", 30),
            id="telegram_pipeline_job",
            next_run_time=datetime.now(timezone.utc),
            max_instances=1,
            coalesce=True,
            misfire_grace_time=None,
            kwargs={"logger": main_logger},
        )
    except Exception:
        main_logger.error("[Telegram] Failed to register scrape job")
        main_logger.error(traceback.format_exc())
        raise

    try:
        scheduler.start()

    except KeyboardInterrupt:
        main_logger.info("[Telegram] Ctrl+C detected, stopping scheduler")

    except Exception:
        main_logger.error("[Telegram] Unexpected scheduler error")
        main_logger.error(traceback.format_exc())

    finally:
        try:
            scheduler.shutdown(wait=False)
        except Exception:
            main_logger.error("[Telegram] Error shutting down scheduler")
            main_logger.error(traceback.format_exc())

        main_logger.info("[Telegram] Scheduler stopped")