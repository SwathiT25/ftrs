"""
main.py — SM Automation Framework
===================================
Launches Facebook, Instagram, Reddit, LinkedIn, YouTube, Pinterest, Snapchat,
and Telegram in parallel. Each platform runs in its own isolated child process
with its own log file. If one platform crashes the others keep running.

Once every scraper process has exited, main.py automatically calls into
ingest.py to load everything from output/ + mapping/ + the unified schema
into the `social_posts` Postgres table — no manual step required between
scraping and ingestion.

YouTube runs THREE pipelines inside ONE child process — Pipeline 1 and
Pipeline 2 run CONCURRENTLY (as threads, since they're I/O-bound HTTP
scraping), then Pipeline 3 runs once both finish:
  ┌─ Pipeline 1: keywordScraper_v2  (YOUTUBE1/scripts/keywordScraper_v2.py)
  │    - Reads YOUTUBE1/config/youtube_keywords.json
  │    - Rotates KEYWORDS_PER_RUN keywords per run (8 parallel worker threads)
  │    - State persisted in YOUTUBE1/logs/hybrid_youtube_batch_state.json
  │    - Dedup via YOUTUBE1/logs/processed_keyword_videos.json
  │    - Appends → output/youtube/youtube_results_YYYYMMDD.jsonl
  │    - Comment DB inserts patched to no-ops (JSONL-only for comments)
  │    - Video-metadata DB upsert LEFT ON (see note below — Pipeline 3
  │      needs these rows to have anything to enrich)
  │
  ├─ Pipeline 2: channel_monitor_v2  (YOUTUBE1/scripts/channel_monitor_v2.py)
  │    - Reads YOUTUBE1/config/youtube_channels.json
  │    - History persisted in YOUTUBE1/channel_history.json
  │    - Appends → output/youtube/youtubeChannel_results_YYYYMMDD.jsonl
  │    - Same comment/video-metadata patching as Pipeline 1
  │
  └─ Pipeline 3: video_metadata_enricher_v2 (YOUTUBE1/scripts/video_metadata_enricher_v2.py)
       - Runs AFTER 1 and 2 finish (not concurrently with them — see note)
       - Has NO JSONL output of its own. It SELECTs every row in the
         Postgres youtube_video_metadata table where
         transcript_fetch_status IS NULL (i.e. rows Pipelines 1/2 just
         upserted), fetches transcript/duration/importance score for
         each, and UPDATEs those same rows back into Postgres.
       - Its own file log goes to YOUTUBE1/logs/video_metadata_enricher.log
         (that's the vendored script's own logging.basicConfig() call,
         separate from this framework's logs/youtube.log).
       - Bounded by YOUTUBE_PIPELINE3_TIMEOUT_SECONDS (see settings below)
         so a stuck enrichment run can never block the whole framework —
         it fires in a daemon thread with a join timeout; if it's still
         running when the timeout hits, this worker logs a warning and
         moves on (the process is free to exit; the daemon thread is
         abandoned since it's non-blocking for interpreter shutdown).

    IMPORTANT — Pipeline 3 depends on Pipeline 1/2's Postgres writes.
    Earlier versions of this file patched upsert_video_metadata to a
    no-op for full JSONL-only isolation — but that means
    youtube_video_metadata would never receive new rows, so the enricher
    would find 0 pending videos every run and do nothing. To make
    Pipeline 3 actually functional, upsert_video_metadata is left
    UNPATCHED (real DB write) for Pipelines 1 & 2; only insert_comments
    (the comments table) stays JSONL-only. If you want Pipeline 3 fully
    disabled and zero DB writes from YouTube at all, remove its call in
    _youtube_worker() and re-add the upsert_video_metadata no-op patch.

    Pipeline 3 is NOT run concurrently with 1/2: if it started at the
    same time, it could easily find 0 pending rows (none upserted yet)
    and exit in the first second while 1/2 are still running 15-40
    minutes — defeating the purpose. Running it after both finish means
    it enriches the full batch they just produced.

    Pipelines 1 and 2 also write to TWO SEPARATE files, not one shared
    file — both vendored scripts internally hardcode the SAME filename
    pattern ("youtube_results_{date}.jsonl") inside their own
    save_results_jsonl(), so patching only OUTPUT_DIR made them collide
    on one file. _youtube_worker() patches save_results_jsonl() itself
    per pipeline instead (see _yt_make_jsonl_saver() below).

    DATE USED IN FILENAMES — IST, not UTC. The vendored scripts' own
    (unpatched) save_results_jsonl() dates files using utc_now(), i.e.
    UTC. Since this deployment runs from India (IST = UTC+5:30), any run
    that starts before ~05:30 IST lands on the PREVIOUS UTC calendar
    day — so a run someone considers to be "today's" run can silently
    write into yesterday's dated file, making it look like "today" never
    produced anything even though it did, just filed a day earlier than
    expected. _yt_make_jsonl_saver() below dates its output files using
    Asia/Kolkata local time instead, so the filename always matches the
    operator's own calendar day.

Pinterest worker:
  - Runs pinscraperJsonOp.py (the scraper) via importlib
  - The scraper writes JSONL rows to pinterest/output/pinterest_YYYY-MM-DD.jsonl
  - After each run, this worker reads ALL .jsonl files from that internal dir,
    merges new records (dedup by pin_id) into the single accumulated JSON array:
        output/pinterest/pinterest_posts.json
  - JSON schema per record:
      platform, keyword, search_url, pin_url, pin_id,
      title, description, hashtags, comment_text, comment_count,
      creator_name, creator_username, media_url, external_link,
      published_date, scraped_at

LinkedIn runs in BATCH mode:
  - Reads linkedin/config/keywords.json
  - Rotates KEYWORDS_PER_BATCH keywords (state in linkedin_keyword_state.txt)
  - Monkey-patches _load_keywords → calls linkedin_pipeline.run()

Telegram worker (Telethon, single-pass — no APScheduler loop):
  - Reads telegram/config.json → telegram_settings, channels, aggression_keywords
  - Uses the existing authenticated telegram/session.session file (Telethon)
  - Iterates every configured channel, pulls messages newer than
    telegram_settings.history_days, up to telegram_settings.message_limit
  - Dedup by "<channel>_<message_id>" against whatever is already in
        output/telegram/telegram_posts.json
  - Merges + atomically rewrites that single accumulated JSON array each run
    (same accumulate-and-merge shape as the Pinterest / Snapchat workers)

Usage:
    python main.py
"""

import asyncio
import importlib
import json
import logging
import multiprocessing
import os
import re
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

# ─────────────────────────────────────────────────────────────
# ROOT PATHS
# ─────────────────────────────────────────────────────────────
BASE_DIR = Path(__file__).resolve().parent

OUTPUT = {
    "facebook":  BASE_DIR / "output" / "facebook",
    "instagram": BASE_DIR / "output" / "instagram",
    "reddit":    BASE_DIR / "output" / "reddit",
    "linkedin":  BASE_DIR / "output" / "linkedin",
    "youtube":   BASE_DIR / "output" / "youtube",
    "pinterest": BASE_DIR / "output" / "pinterest",
    "snapchat":  BASE_DIR / "output" / "snapchat",
    "telegram":  BASE_DIR / "output" / "telegram",
}

LOGS_DIR = BASE_DIR / "logs"

# ─────────────────────────────────────────────────────────────
# INGESTION SETTINGS (runs automatically once all scrapers finish)
# ─────────────────────────────────────────────────────────────
RUN_INGEST_AUTOMATICALLY = True

# ─────────────────────────────────────────────────────────────
# PINTEREST SETTINGS
# ─────────────────────────────────────────────────────────────
PINTEREST_DIR          = BASE_DIR / "pinterest"
PINTEREST_SCRAPER_FILE = PINTEREST_DIR / "pinscraperJsonOp.py"
PINTEREST_SCRAPER_OUTPUT_DIR = PINTEREST_DIR / "output"
PINTEREST_POSTS_FILE = OUTPUT["pinterest"] / "pinterest_posts.json"

# ─────────────────────────────────────────────────────────────
# LINKEDIN BATCH SETTINGS
# ─────────────────────────────────────────────────────────────
LINKEDIN_KEYWORDS_FILE = BASE_DIR / "linkedin" / "config" / "keywords.json"
LINKEDIN_STATE_FILE    = BASE_DIR / "linkedin" / "linkedin_keyword_state.txt"
KEYWORDS_PER_BATCH     = 10

# ─────────────────────────────────────────────────────────────
# YOUTUBE SETTINGS (v4 — JSONL-only mode, separate files per pipeline, IST dates)
# ─────────────────────────────────────────────────────────────
# YOUTUBE1/ is a self-contained project (its own .env with YOUTUBE_DB_*
# creds, config/, logs/, output/). Its two pipelines normally insert
# straight into Postgres (youtube_monitoring_data + youtube_video_metadata)
# AND write JSONL into YOUTUBE1/output/. main.py runs them in JSONL-only
# mode instead: it patches each module's insert_comments to a no-op, AND
# replaces save_results_jsonl itself (not just OUTPUT_DIR) so each pipeline
# writes its own distinctly-named file straight into output/youtube/,
# dated by IST local time — see _yt_make_jsonl_saver().
#
# CONFIRMED BUG in an earlier version of this file: both
# keywordScraper_v2.py and channel_monitor_v2.py hardcode the SAME
# filename pattern inside their own save_results_jsonl() —
# f"youtube_results_{date}.jsonl" — regardless of module name. Patching
# only OUTPUT_DIR therefore made both pipelines silently write into (and
# stomp on) the exact same file. Patching save_results_jsonl() per
# pipeline is the only way to get two separate files without editing the
# vendored scripts on disk.
#
# CONFIRMED BUG #2: the vendored save_results_jsonl() in both scripts
# dates its output using utc_now() — UTC, not IST. From India (UTC+5:30),
# any run starting before ~05:30 IST lands on the PREVIOUS UTC day, so a
# run an operator considers "today's" run can silently file under
# yesterday's date. _yt_make_jsonl_saver() below dates by Asia/Kolkata
# local time instead, so "today's file" always means the same thing to
# both the code and the person checking it.
#
# IMPORTANT: YOUTUBE1/scripts/keywordScraper_v2.py and
# YOUTUBE1/scripts/channel_monitor_v2.py still contain hardcoded internal
# imports left over from before the project folder was renamed to
# YOUTUBE1, e.g.:
#     from youtube.utils.PipelineRunLogger import PipelineRunLogger
# Rather than patch every vendored script, _youtube_worker() registers
# sys.modules["youtube"] as an alias for the real "YOUTUBE1" package before
# importing anything else, so those hardcoded imports resolve unchanged.
YOUTUBE_PKG_NAME = "YOUTUBE1"
YOUTUBE_DIR      = BASE_DIR / YOUTUBE_PKG_NAME
YOUTUBE_TZ       = ZoneInfo("Asia/Kolkata")

# Output filenames — deliberately DIFFERENT from each other so the two
# pipelines never collide:
YOUTUBE_KEYWORD_FILE_PREFIX = "youtube_results"          # Pipeline 1
YOUTUBE_CHANNEL_FILE_PREFIX = "youtubeChannel_results"    # Pipeline 2
# Pipeline 3 (video_metadata_enricher_v2) has no JSONL output of its own —
# it reads/writes Postgres youtube_video_metadata directly. See the DB
# dependency note in the module docstring above.

# Hard ceiling on how long Pipeline 3 (transcript/metadata enrichment) is
# allowed to run before this worker gives up waiting on it and lets the
# process exit anyway. It runs in a daemon thread specifically so a
# timeout here doesn't leave the process hanging — see _youtube_worker().
YOUTUBE_PIPELINE3_TIMEOUT_SECONDS = 60 * 60  # 1 hour

# ─────────────────────────────────────────────────────────────
# TELEGRAM SETTINGS (Telethon — single pass per run, no APScheduler)
# ─────────────────────────────────────────────────────────────
TELEGRAM_DIR          = BASE_DIR / "Telegram"
TELEGRAM_CONFIG_FILE  = TELEGRAM_DIR / "config" / "config.json"
TELEGRAM_SESSION_NAME = str(TELEGRAM_DIR / "session")


# ─────────────────────────────────────────────────────────────
# FOLDER CREATION
# ─────────────────────────────────────────────────────────────
def create_folders() -> None:
    for path in list(OUTPUT.values()) + [LOGS_DIR]:
        path.mkdir(parents=True, exist_ok=True)
    PINTEREST_DIR.mkdir(parents=True, exist_ok=True)
    PINTEREST_SCRAPER_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    TELEGRAM_DIR.mkdir(parents=True, exist_ok=True)


# ─────────────────────────────────────────────────────────────
# LOGGER FACTORY
# ─────────────────────────────────────────────────────────────
def setup_logger(name: str, log_file: Path) -> logging.Logger:
    logger = logging.getLogger(name)
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    # video_metadata_enricher_v2.py calls logging.basicConfig() at import
    # time, which installs a handler on the ROOT logger pointed at
    # YOUTUBE1/logs/video_metadata_enricher.log. Loggers propagate to root
    # by default, so without this every platform's log lines would also
    # get duplicated into that file the moment that module is imported.
    logger.propagate = False
    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    for handler in [
        logging.FileHandler(log_file, encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ]:
        handler.setFormatter(fmt)
        logger.addHandler(handler)
    return logger


# ─────────────────────────────────────────────────────────────
# LINKEDIN BATCH HELPERS
# ─────────────────────────────────────────────────────────────
def _linkedin_load_all_keywords() -> list:
    with open(LINKEDIN_KEYWORDS_FILE, "r", encoding="utf-8") as f:
        return json.load(f).get("keywords", [])


def _linkedin_get_batch() -> list:
    keywords = _linkedin_load_all_keywords()
    if not keywords:
        raise ValueError(f"No keywords found in {LINKEDIN_KEYWORDS_FILE}")

    if not LINKEDIN_STATE_FILE.exists():
        LINKEDIN_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        LINKEDIN_STATE_FILE.write_text("0", encoding="utf-8")

    try:
        start_idx = int(LINKEDIN_STATE_FILE.read_text(encoding="utf-8").strip())
    except (ValueError, OSError):
        start_idx = 0

    batch = [keywords[(start_idx + i) % len(keywords)]
             for i in range(KEYWORDS_PER_BATCH)]

    next_idx = (start_idx + KEYWORDS_PER_BATCH) % len(keywords)
    LINKEDIN_STATE_FILE.write_text(str(next_idx), encoding="utf-8")
    return batch


# ─────────────────────────────────────────────────────────────
# YOUTUBE v4 HELPERS (YOUTUBE1/ — Postgres-backed pipelines, run JSONL-only)
# ─────────────────────────────────────────────────────────────

def _yt_count_config_items(config_file: Path, list_key: str) -> int | None:
    """
    Peek at youtube_keywords.json / youtube_channels.json to log how many
    items this run is about to work through, and to catch a genuinely
    empty/misconfigured file BEFORE the pipeline burns time on nothing.
    Never raises — a bad config file here shouldn't stop the pipeline;
    it'll surface its own clearer error when it loads the file itself.
    """
    try:
        with open(config_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        items = data.get(list_key, [])
        return len(items)
    except Exception:
        return None


def _yt_today_str() -> str:
    """Today's date in the operator's own calendar day (Asia/Kolkata), YYYYMMDD."""
    return datetime.now(YOUTUBE_TZ).strftime("%Y%m%d")


def _yt_make_jsonl_saver(output_dir: Path, filename_prefix: str, log: logging.Logger):
    """
    Build a drop-in replacement for a pipeline module's save_results_jsonl(records).

    Both keywordScraper_v2.py and channel_monitor_v2.py hardcode their own
    filename pattern internally (both use "youtube_results_{date}.jsonl",
    dated by UTC via their own utc_now()), so simply patching OUTPUT_DIR
    still makes them collide on one file, AND dates that file a day behind
    for any run starting before ~05:30 IST. This returns a function with
    the SAME signature/contract as the original (records -> Path|None,
    appends one JSON object per line, returns None for an empty record
    list) but writes to
        output_dir / f"{filename_prefix}_{YYYYMMDD}.jsonl"
    using Asia/Kolkata local time for YYYYMMDD instead — and logs exactly
    how many lines were written, so a "nothing extracted" run is visible
    in logs/youtube.log instead of looking identical to success.
    """
    def _saver(records):
        if not records:
            log.info("[YouTube] %s — no records to write this run.", filename_prefix)
            return None

        date_str = datetime.now(YOUTUBE_TZ).strftime("%Y%m%d")
        output_file = output_dir / f"{filename_prefix}_{date_str}.jsonl"
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
            with open(output_file, "a", encoding="utf-8") as f:
                for row in records:
                    f.write(json.dumps(row, ensure_ascii=False, default=str))
                    f.write("\n")
            log.info(
                "[YouTube] %s — wrote %d record(s) → %s",
                filename_prefix, len(records), output_file,
            )
            return output_file
        except Exception:
            log.exception("[YouTube] %s — failed writing to %s", filename_prefix, output_file)
            return None

    return _saver


def _yt_run_pipeline(
    pipeline_label: str,
    module_path: str,
    log: logging.Logger,
    patches: dict | None = None,
    strip_argv: bool = False,
) -> None:
    """
    Import + run one YOUTUBE1 pipeline module's main(), with a start/elapsed
    heartbeat in the log. Pipelines are slow by design — deliberate 2-6s /
    1-3s sleeps between requests to avoid getting rate-limited by YouTube —
    and each only writes its JSONL output once its *entire* batch finishes.
    Without this heartbeat, a normal 15-40 minute run looks identical to a
    hang in the logs. Exceptions are caught here so the caller can safely
    run the next pipeline even if this one fails.

    `patches`, if given, is a dict of {attribute_name: value} applied to the
    imported module object *after* import but *before* calling main() —
    e.g. overriding save_results_jsonl or insert_comments redirects the
    pipeline's behavior for this run without editing the vendored script on
    disk. Since the module's own functions look up these names as globals
    at call time (not at import time), this works even though
    save_results_jsonl/insert_comments/etc. are called by bare name inside
    main().

    Each patch is verified immediately after being applied: if the target
    module does NOT already define that attribute (i.e. this is the first
    time setattr() is creating it rather than overriding an existing
    module-level name), the patch has almost certainly NOT taken effect —
    the vendored script's own functions are calling some other name (a
    different import, a class method, a differently-spelled function) by
    bare name internally, so setting a same-named attribute on the module
    object does nothing for them. This is logged as an explicit warning so
    a "channel results file never appears" symptom is diagnosable from
    logs/youtube.log instead of failing completely silently.

    `strip_argv`, if True, temporarily reduces sys.argv to just argv[0]
    for the duration of the import (restored immediately after). Only
    video_metadata_enricher_v2.py needs this — it calls argparse.parse_args()
    at module import time (for --retry-ip-blocked), and left alone that
    parses THIS process's real argv, which errors on "unrecognized
    arguments" if main.py was invoked with anything unrelated. This must
    stay opt-in and off by default: Pipelines 1 & 2 run concurrently as
    threads sharing this one process's sys.argv, so unconditionally
    mutating it here would be a data race between them. Only Pipeline 3
    (run strictly after 1 & 2 have finished) opts in.
    """
    log.info("=" * 55)
    log.info("[YouTube] Starting %s", pipeline_label)
    log.info("=" * 55)

    start = time.perf_counter()
    try:
        if strip_argv:
            _orig_argv = sys.argv
            sys.argv = [sys.argv[0]] if sys.argv else ["main.py"]
            try:
                module = importlib.import_module(module_path)
            finally:
                sys.argv = _orig_argv
        else:
            module = importlib.import_module(module_path)

        if patches:
            for attr, value in patches.items():
                had_attr_before = hasattr(module, attr)
                setattr(module, attr, value)
                if not had_attr_before:
                    log.warning(
                        "[YouTube] %s — patch target '%s' did NOT already exist on "
                        "module '%s' before patching. This usually means the "
                        "vendored script does not call this name directly at its "
                        "top level, so this patch may silently have NO effect on "
                        "its actual behavior. Verify %s's own source for how it "
                        "really saves/records results.",
                        pipeline_label, attr, module_path, module_path,
                    )
            log.info(
                "[YouTube] %s — patched: %s",
                pipeline_label, ", ".join(patches.keys()),
            )
        module.main()
        elapsed = time.perf_counter() - start
        log.info("[YouTube] %s completed in %.1f min.", pipeline_label, elapsed / 60)
    except Exception:
        elapsed = time.perf_counter() - start
        log.exception(
            "[YouTube] %s raised an exception after %.1f min.",
            pipeline_label, elapsed / 60,
        )


def _yt_alias_package(log: logging.Logger) -> bool:
    """
    Import the real "YOUTUBE1" package and register it in sys.modules under
    the literal name "youtube" as well, so the vendored pipeline scripts'
    hardcoded `from youtube.xxx import yyy` imports resolve to YOUTUBE1/
    without needing every internal file rewritten.

    Must run once per child process, before importing any YOUTUBE1.scripts.*
    module. Returns True on success.
    """
    sm_root = str(BASE_DIR)
    if sm_root not in sys.path:
        sys.path.insert(0, sm_root)

    # Pre-load YOUTUBE1's own .env (DB creds) BEFORE importing anything
    # from it, in case any vendored module resolves its own dotenv path
    # incorrectly. load_dotenv() never overrides a variable already
    # present in os.environ, so loading YOUTUBE1/.env here first guarantees
    # these values are already set no matter what any internal
    # load_dotenv() call inside YOUTUBE1 resolves to.
    yt_env_file = YOUTUBE_DIR / ".env"
    if yt_env_file.exists():
        load_dotenv(yt_env_file, override=False)
        log.info("[YouTube] Pre-loaded environment variables from %s", yt_env_file)
    else:
        log.warning(
            "[YouTube] No .env file found at %s — YOUTUBE_DB_* variables "
            "must already be set in the environment or in %s.",
            yt_env_file, BASE_DIR / ".env",
        )

    # Evict any stale cached copies from a previous worker invocation in
    # this same interpreter (relevant if the start method is "fork").
    for mod_name in list(sys.modules.keys()):
        if (
            mod_name == "youtube"
            or mod_name.startswith("youtube.")
            or mod_name == YOUTUBE_PKG_NAME
            or mod_name.startswith(YOUTUBE_PKG_NAME + ".")
        ):
            sys.modules.pop(mod_name, None)

    try:
        real_pkg = importlib.import_module(YOUTUBE_PKG_NAME)
        sys.modules["youtube"] = real_pkg
        log.info(
            "[YouTube] Registered sys.modules['youtube'] -> %s package (%s).",
            YOUTUBE_PKG_NAME, YOUTUBE_DIR,
        )
        return True
    except Exception:
        log.exception(
            "[YouTube] Failed to import the '%s' package from %s.",
            YOUTUBE_PKG_NAME, BASE_DIR,
        )
        return False


# ─────────────────────────────────────────────────────────────
# TELEGRAM HELPERS (Telethon — single pass per invocation)
# ─────────────────────────────────────────────────────────────

def _tg_safe_get(channel, message, field_name, getter, default, log):
    try:
        return getter()
    except Exception:
        log.error(
            "[Telegram] STRUCTURE CHANGE / FIELD ERROR -> channel=%s message_id=%s field='%s'",
            channel, getattr(message, "id", "unknown"), field_name,
        )
        log.debug("[Telegram] field error traceback", exc_info=True)
        return default


def _tg_load_existing_posts(output_file: Path, log) -> tuple[list, set]:
    if not output_file.exists():
        return [], set()
    try:
        with open(output_file, "r", encoding="utf-8") as f:
            existing = json.load(f)
        if not isinstance(existing, list):
            log.warning("[Telegram] %s is not a JSON array — resetting.", output_file)
            return [], set()
        existing_ids = {
            f"{row.get('channel')}_{row.get('message_id')}"
            for row in existing
            if row.get("channel") is not None and row.get("message_id") is not None
        }
        log.info("[Telegram] Loaded %d existing messages from %s", len(existing), output_file)
        return existing, existing_ids
    except Exception as exc:
        log.warning("[Telegram] Could not read %s: %s — starting fresh.", output_file, exc)
        return [], set()


def _tg_save_posts(all_posts: list, output_file: Path, log) -> None:
    tmp_file = output_file.with_suffix(".tmp")
    try:
        output_file.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(all_posts, f, ensure_ascii=False, indent=2, default=str)
        tmp_file.replace(output_file)
        log.info("[Telegram] Saved %d total messages → %s", len(all_posts), output_file)
    except Exception as exc:
        log.error("[Telegram] Failed to save %s: %s", output_file, exc)
        try:
            tmp_file.unlink(missing_ok=True)
        except Exception:
            pass


async def _tg_scrape_channel(client, channel: str, tg_settings: dict,
                              aggression_keywords: list, start_date: datetime,
                              existing_ids: set, log) -> list:
    from zoneinfo import ZoneInfo

    new_messages = []
    log.info("[Telegram] Scraping channel: %s", channel)

    try:
        async for message in client.iter_messages(channel, limit=tg_settings["message_limit"]):
            try:
                if message.date.replace(tzinfo=None) < start_date:
                    break

                unique_id = f"{channel}_{message.id}"
                if unique_id in existing_ids:
                    continue
                existing_ids.add(unique_id)

                telegram_post_url = f"https://t.me/{channel}/{message.id}"

                text = _tg_safe_get(
                    channel, message, "text", lambda: message.text or "", "", log
                )

                try:
                    if text.strip():
                        from langdetect import detect_langs
                        detections = detect_langs(text)
                        language = detections[0].lang
                        content_language_confidence = round(detections[0].prob, 4)
                    else:
                        language = "unknown"
                        content_language_confidence = None
                except Exception:
                    language = "unknown"
                    content_language_confidence = None
                    log.debug("[Telegram] Language detection failed for %s_%s",
                              channel, message.id, exc_info=True)

                extracted_urls = re.findall(r"https?://\S+", text)
                urls = [u for u in extracted_urls if "t.me/" not in u]

                image_url = video_url = audio_url = document_url = None

                has_photo = _tg_safe_get(
                    channel, message, "photo", lambda: bool(message.photo), False, log
                )
                if has_photo:
                    image_url = telegram_post_url

                has_media_document = _tg_safe_get(
                    channel, message, "media.document",
                    lambda: bool(message.media and hasattr(message.media, "document")),
                    False, log,
                )
                if has_media_document:
                    mime_type = _tg_safe_get(
                        channel, message, "media.document.mime_type",
                        lambda: message.media.document.mime_type or "", "", log,
                    )
                    if mime_type.startswith("video"):
                        video_url = telegram_post_url
                    elif mime_type.startswith("audio"):
                        audio_url = telegram_post_url
                    else:
                        document_url = telegram_post_url

                aggression_detected = any(
                    word.lower() in text.lower() for word in aggression_keywords
                )

                now_scraped = datetime.utcnow()

                utc_time = message.date
                if utc_time.tzinfo is None:
                    utc_time = utc_time.replace(tzinfo=timezone.utc)
                else:
                    utc_time = utc_time.astimezone(timezone.utc)

                ist_time = utc_time.astimezone(ZoneInfo("Asia/Kolkata"))
                display_time = ist_time.strftime("%b %d at %I:%M %p")

                views = _tg_safe_get(channel, message, "views", lambda: message.views, None, log)
                forwards = _tg_safe_get(
                    channel, message, "forwards", lambda: message.forwards, None, log
                )

                data = {
                    "platform": "telegram",
                    "channel": channel,
                    "message_id": message.id,
                    "created_at_utc": utc_time.isoformat(),
                    "created_at_ist": ist_time.isoformat(),
                    "display_time": display_time,
                    "scraped_at": now_scraped.isoformat(),
                    "language": language,
                    "content_language_confidence": content_language_confidence,
                    "telegram_post_url": telegram_post_url,
                    "text": text,
                    "views": views,
                    "forwards": forwards,
                    "media": {
                        "image_post_url": image_url,
                        "video_post_url": video_url,
                        "audio_post_url": audio_url,
                        "document_post_url": document_url,
                    },
                    "urls": urls,
                    "aggression_detected": aggression_detected,
                    "entities": [],
                    "aggression_score": None,
                    "violence_score": None,
                    "credibility_score": None,
                }
                new_messages.append(data)

            except Exception:
                log.error(
                    "[Telegram] ERROR PROCESSING MESSAGE -> channel=%s message_id=%s",
                    channel, getattr(message, "id", "unknown"), exc_info=True,
                )
                continue

    except Exception as exc:
        log.error("[Telegram] ERROR IN CHANNEL %s: %s", channel, exc, exc_info=True)

    return new_messages


async def _tg_run_scrape(output_file: Path, log) -> None:
    from telethon import TelegramClient

    with open(TELEGRAM_CONFIG_FILE, "r", encoding="utf-8") as f:
        config = json.load(f)

    tg_settings          = config["telegram_settings"]
    channels             = config["channels"]
    aggression_keywords  = config.get("aggression_keywords", [])

    api_id   = tg_settings["api_id"]
    api_hash = tg_settings["api_hash"]

    end_date   = datetime.utcnow()
    start_date = end_date - timedelta(days=tg_settings["history_days"])

    existing_posts, existing_ids = _tg_load_existing_posts(output_file, log)

    client = TelegramClient(TELEGRAM_SESSION_NAME, api_id, api_hash)

    all_new_messages: list = []
    await client.start()
    log.info("[Telegram] Client connected successfully (session: %s).", TELEGRAM_SESSION_NAME)
    try:
        for channel in channels:
            new_messages = await _tg_scrape_channel(
                client, channel, tg_settings, aggression_keywords,
                start_date, existing_ids, log,
            )
            all_new_messages.extend(new_messages)
            log.info("[Telegram] %s → %d new messages", channel, len(new_messages))
    finally:
        await client.disconnect()
        log.info("[Telegram] Client disconnected.")

    existing_posts.extend(all_new_messages)
    _tg_save_posts(existing_posts, output_file, log)

    log.info(
        "[Telegram] Scrape complete. New messages: %d | Total accumulated: %d",
        len(all_new_messages), len(existing_posts),
    )


# ─────────────────────────────────────────────────────────────
# PROCESS WORKERS — one per platform, fully isolated
# ─────────────────────────────────────────────────────────────

def _facebook_worker(output_folder: str) -> None:
    log = setup_logger("facebook", LOGS_DIR / "facebook.log")
    log.info("Facebook process started (PID %s).", os.getpid())
    try:
        from facebook.facebook_data import run as facebook_run
        facebook_run(output_folder=output_folder, logger=log)
        log.info("Facebook completed successfully.")
    except Exception as exc:
        log.exception("Facebook raised an unhandled exception: %s", exc)
    finally:
        log.info("Facebook process exiting.")


def _instagram_worker(output_folder: str) -> None:
    log = setup_logger("instagram", LOGS_DIR / "instagram.log")
    log.info("Instagram process started (PID %s).", os.getpid())
    try:
        from instagram.instagram import run as instagram_run
        instagram_run(output_folder=output_folder, logger=log)
        log.info("Instagram completed successfully.")
    except Exception as exc:
        log.exception("Instagram raised an unhandled exception: %s", exc)
    finally:
        log.info("Instagram process exiting.")


def _reddit_worker(output_folder: str) -> None:
    log = setup_logger("reddit", LOGS_DIR / "reddit.log")
    log.info("Reddit process started (PID %s).", os.getpid())
    try:
        from reddit.reddit_data import run as reddit_run
        reddit_run(output_folder=output_folder, logger=log)
        log.info("Reddit completed successfully.")
    except Exception as exc:
        log.exception("Reddit raised an unhandled exception: %s", exc)
    finally:
        log.info("Reddit process exiting.")


def _linkedin_worker(output_folder: str) -> None:
    log = setup_logger("linkedin", LOGS_DIR / "linkedin.log")
    log.info("LinkedIn process started (PID %s).", os.getpid())
    _lp   = None
    _orig = None
    try:
        batch = _linkedin_get_batch()
        log.info(
            "LinkedIn batch — %d keywords | first: '%s' | state → %s",
            len(batch), batch[0] if batch else "—", LINKEDIN_STATE_FILE,
        )
        linkedin_dir = str(BASE_DIR / "linkedin")
        if linkedin_dir not in sys.path:
            sys.path.insert(0, linkedin_dir)
        import linkedin.linkedin_pipeline as _lp
        _orig = _lp._load_keywords
        _lp._load_keywords = lambda: batch
        log.info("Monkey-patched linkedin_pipeline._load_keywords with batch.")
        log.info("Calling linkedin_pipeline.run() …")
        _lp.run(output_folder=output_folder, logger=log)
        log.info("LinkedIn pipeline completed successfully.")
    except Exception as exc:
        log.exception("LinkedIn raised an unhandled exception: %s", exc)
    finally:
        if _lp is not None and _orig is not None:
            _lp._load_keywords = _orig
        log.info("LinkedIn process exiting.")


def _snapchat_worker(output_folder: str) -> None:
    log = setup_logger("snapchat", LOGS_DIR / "snapchat.log")
    log.info("Snapchat process started (PID %s).", os.getpid())

    snapchat_dir    = BASE_DIR / "snapchat"
    output_dir      = Path(output_folder)           # = output/snapchat/
    search_file     = output_dir / "snap_search_results.json"
    metadata_file   = output_dir / "snapchat_posts.json"
    posts_file      = output_dir / "snapchat_posts.json"

    output_dir.mkdir(parents=True, exist_ok=True)

    for path_str in (str(snapchat_dir), str(BASE_DIR)):
        if path_str not in sys.path:
            sys.path.insert(0, path_str)

    try:
        os.chdir(snapchat_dir)
        log.info("[Snapchat] Working directory set to: %s", snapchat_dir)
    except Exception as exc:
        log.error("[Snapchat] Failed to chdir to %s: %s", snapchat_dir, exc)

    try:
        log.info("[Snapchat] Running search scraper...")
        for mod in list(sys.modules.keys()):
            if "snap_search" in mod or "snap_spotlight" in mod:
                sys.modules.pop(mod, None)
        from collectors.snap_search_scraper import run_search_scraper  # type: ignore
        result = run_search_scraper()
        log.info("[Snapchat] Search scraper completed (result: %s).", result)
    except Exception as exc:
        log.exception("[Snapchat] Search scraper failed: %s", exc)

    try:
        log.info("[Snapchat] Running spotlight extractor...")
        for mod in list(sys.modules.keys()):
            if "snap_spotlight" in mod:
                sys.modules.pop(mod, None)
        from collectors.snap_spotlight_extractor import run_spotlight_extractor  # type: ignore
        run_spotlight_extractor()
        log.info("[Snapchat] Spotlight extractor completed.")
    except Exception as exc:
        log.exception("[Snapchat] Spotlight extractor failed: %s", exc)

    try:
        search_rows: list = []
        if search_file.exists():
            with open(search_file, "r", encoding="utf-8") as f:
                search_rows = json.load(f) or []
        log.info("[Snapchat] search_results: %d records", len(search_rows))

        meta_rows: list = []
        if metadata_file.exists():
            with open(metadata_file, "r", encoding="utf-8") as f:
                meta_rows = json.load(f) or []
        log.info("[Snapchat] spotlight_metadata: %d records", len(meta_rows))

        meta_by_url: dict = {}
        for row in meta_rows:
            url = str(row.get("spotlight_url") or "").strip().split("?")[0].rstrip("/")
            if url:
                meta_by_url[url] = row

        seen_urls: set = set()
        merged: list = []

        for sr in search_rows:
            url = str(sr.get("spotlight_url") or "").strip().split("?")[0].rstrip("/")
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)

            creator_username = None
            m = re.search(r"/@([^/]+)/spotlight/", url, re.IGNORECASE)
            if m:
                creator_username = m.group(1)

            if url in meta_by_url:
                record = dict(meta_by_url[url])
                record.setdefault("anchor_text", sr.get("anchor_text"))
                record.setdefault("platform", "snapchat")
            else:
                record = {
                    "spotlight_url":    url,
                    "platform":         "snapchat",
                    "search_term":      sr.get("search_term"),
                    "crawler_run_id":   sr.get("crawler_run_id"),
                    "collected_at_utc": sr.get("collected_at_utc"),
                    "anchor_text":      sr.get("anchor_text"),
                    "creator":          (f"https://www.snapchat.com/@{creator_username}"
                                         if creator_username else None),
                    "title":            None,
                    "caption":          None,
                    "language":         None,
                    "posted_at":        None,
                    "hashtags":         None,
                    "view_count":       None,
                    "likes":            None,
                    "comments":         None,
                    "shares":           None,
                    "scraped_at_utc":   None,
                }
            merged.append(record)

        for url, row in meta_by_url.items():
            if url not in seen_urls:
                seen_urls.add(url)
                merged.append(dict(row))

        with open(posts_file, "w", encoding="utf-8") as f:
            json.dump(merged, f, ensure_ascii=False, indent=2, default=str)
        log.info(
            "[Snapchat] snapchat_posts.json written: %d total records "
            "(%d with full metadata, %d search-only).",
            len(merged),
            sum(1 for r in merged if r.get("title") is not None),
            sum(1 for r in merged if r.get("title") is None),
        )

        if not search_file.exists():
            with open(search_file, "w", encoding="utf-8") as f:
                json.dump([], f, ensure_ascii=False, indent=2)
            log.info("[Snapchat] Created empty fallback snap_search_results.json")

    except Exception as exc:
        log.exception("[Snapchat] Merge step failed: %s", exc)
        for fpath, label in [(search_file, "snap_search_results"),
                             (posts_file,  "snapchat_posts")]:
            if not fpath.exists():
                with open(fpath, "w", encoding="utf-8") as f:
                    json.dump([], f, ensure_ascii=False, indent=2)
                log.info("[Snapchat] Created empty fallback %s.json", label)

    log.info("Snapchat process exiting.")


# ─────────────────────────────────────────────────────────────
# PINTEREST HELPERS
# ─────────────────────────────────────────────────────────────

def _pinterest_load_existing_posts(output_file: Path, log) -> tuple[list, set]:
    if not output_file.exists():
        return [], set()
    try:
        with open(output_file, "r", encoding="utf-8") as f:
            existing_posts = json.load(f)
        if not isinstance(existing_posts, list):
            log.warning("[Pinterest] %s is not a JSON array — resetting.", output_file)
            return [], set()
        existing_ids = {
            str(r.get("pin_id", ""))
            for r in existing_posts
            if r.get("pin_id")
        }
        log.info(
            "[Pinterest] Loaded %d existing posts from %s",
            len(existing_posts), output_file,
        )
        return existing_posts, existing_ids
    except Exception as exc:
        log.warning("[Pinterest] Could not read %s: %s — starting fresh.", output_file, exc)
        return [], set()


def _pinterest_read_scraper_jsonl(scraper_output_dir: Path, log) -> list:
    records: list = []

    if not scraper_output_dir.exists():
        log.warning(
            "[Pinterest] Scraper output dir not found: %s — nothing to merge.",
            scraper_output_dir,
        )
        return records

    jsonl_files = sorted(scraper_output_dir.glob("pinterest_*.jsonl"))

    if not jsonl_files:
        log.info("[Pinterest] No .jsonl files found in %s.", scraper_output_dir)
        return records

    for jf in jsonl_files:
        file_count = 0
        try:
            with open(jf, "r", encoding="utf-8") as f:
                for lineno, line in enumerate(f, start=1):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                        records.append(row)
                        file_count += 1
                    except json.JSONDecodeError as exc:
                        log.warning(
                            "[Pinterest] JSON parse error in %s line %d: %s",
                            jf.name, lineno, exc,
                        )
        except Exception as exc:
            log.warning("[Pinterest] Could not read %s: %s", jf, exc)
            continue

        log.info("[Pinterest] Read %d records from %s", file_count, jf.name)

    log.info("[Pinterest] Total raw records from scraper JSONL: %d", len(records))
    return records


def _pinterest_merge_and_save(
    new_records: list,
    existing_posts: list,
    existing_ids: set,
    output_file: Path,
    log,
) -> int:
    added = 0

    for record in new_records:
        pin_id = str(record.get("pin_id", "")).strip()

        if not pin_id:
            existing_posts.append(_pinterest_serialise(record))
            added += 1
            continue

        if pin_id in existing_ids:
            continue

        existing_ids.add(pin_id)
        existing_posts.append(_pinterest_serialise(record))
        added += 1

    log.info(
        "[Pinterest] Merge complete: %d new records added. Total in file: %d",
        added, len(existing_posts),
    )

    tmp_file = output_file.with_suffix(".tmp")
    try:
        output_file.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(existing_posts, f, ensure_ascii=False, indent=2, default=str)
        tmp_file.replace(output_file)
        log.info("[Pinterest] Saved %d total posts → %s", len(existing_posts), output_file)
    except Exception as exc:
        log.error("[Pinterest] Failed to save %s: %s", output_file, exc)
        try:
            tmp_file.unlink(missing_ok=True)
        except Exception:
            pass

    return added


def _pinterest_serialise(record: dict) -> dict:
    out = {}
    for k, v in record.items():
        if isinstance(v, datetime):
            out[k] = v.isoformat()
        else:
            out[k] = v
    return out


def _pinterest_worker(output_folder: str) -> None:
    log = setup_logger("pinterest", LOGS_DIR / "pinterest.log")
    log.info("Pinterest process started (PID %s).", os.getpid())

    output_file = Path(output_folder) / "pinterest_posts.json"

    if not PINTEREST_SCRAPER_FILE.exists():
        log.error(
            "[Pinterest] Scraper not found: %s — skipping.",
            PINTEREST_SCRAPER_FILE,
        )
        return

    keywords_file = PINTEREST_DIR / "config" / "keywords.json"
    if not keywords_file.exists():
        log.error(
            "[Pinterest] Keywords file not found: %s — skipping.",
            keywords_file,
        )
        return

    try:
        with open(keywords_file, "r", encoding="utf-8") as f:
            kw_data = json.load(f)
        keywords_list = kw_data.get("keywords", [])
        if not keywords_list:
            log.warning("[Pinterest] No keywords found in %s — scraper will have nothing to do.", keywords_file)
        else:
            log.info("[Pinterest] Found %d keywords to scrape.", len(keywords_list))
    except Exception as exc:
        log.error("[Pinterest] Failed to load keywords: %s — skipping.", exc)
        return

    for path_str in (str(PINTEREST_DIR), str(BASE_DIR)):
        if path_str not in sys.path:
            sys.path.insert(0, path_str)

    import importlib.util

    for mod_name in (
        "pinscraperJsonOp",
        "pinterest_daily_scraper",
        "avatar_manager",
        "alert_manager",
    ):
        sys.modules.pop(mod_name, None)

    try:
        spec = importlib.util.spec_from_file_location(
            "pinscraperJsonOp",
            str(PINTEREST_SCRAPER_FILE),
        )
        scraper_mod = importlib.util.module_from_spec(spec)
        sys.modules["pinscraperJsonOp"] = scraper_mod
        spec.loader.exec_module(scraper_mod)
    except Exception as exc:
        log.exception("[Pinterest] Failed to import scraper: %s", exc)
        return

    try:
        log.info("[Pinterest] Calling pinscraperJsonOp.main() ...")
        scraper_mod.main()
        log.info("[Pinterest] Scraper main() completed.")
    except Exception as exc:
        log.exception("[Pinterest] Scraper main() raised an unhandled exception: %s", exc)

    jsonl_files = sorted(PINTEREST_SCRAPER_OUTPUT_DIR.glob("pinterest_*.jsonl"))
    if jsonl_files:
        log.info("[Pinterest] Found %d JSONL files in scraper output dir:", len(jsonl_files))
        for jf in jsonl_files:
            log.info("  - %s (%d bytes)", jf.name, jf.stat().st_size)
    else:
        log.warning("[Pinterest] No JSONL files found in scraper output dir: %s", PINTEREST_SCRAPER_OUTPUT_DIR)

    new_records = _pinterest_read_scraper_jsonl(PINTEREST_SCRAPER_OUTPUT_DIR, log)
    existing_posts, existing_ids = _pinterest_load_existing_posts(output_file, log)

    if new_records:
        added = _pinterest_merge_and_save(
            new_records, existing_posts, existing_ids, output_file, log
        )
        log.info(
            "[Pinterest] Done. %d new pins added this run. "
            "Total accumulated: %d. File: %s",
            added, len(existing_posts), output_file,
        )
    else:
        log.info("[Pinterest] No new records from scraper. Maintaining existing data.")
        if not existing_posts:
            output_file.parent.mkdir(parents=True, exist_ok=True)
            try:
                with open(output_file, "w", encoding="utf-8") as f:
                    json.dump([], f, ensure_ascii=False, indent=2)
                log.info("[Pinterest] Created empty %s", output_file)
            except Exception as exc:
                log.error("[Pinterest] Failed to create initial %s: %s", output_file, exc)
        else:
            log.info(
                "[Pinterest] Keeping existing %d posts in %s",
                len(existing_posts), output_file
            )
    log.info("Pinterest process exiting.")


def _telegram_worker(output_folder: str) -> None:
    log = setup_logger("telegram", LOGS_DIR / "telegram.log")
    log.info("Telegram process started (PID %s).", os.getpid())

    output_file = Path(output_folder) / "telegram_posts.json"

    if not TELEGRAM_CONFIG_FILE.exists():
        log.error("[Telegram] Config file not found: %s — skipping.", TELEGRAM_CONFIG_FILE)
        return

    session_file = Path(TELEGRAM_SESSION_NAME + ".session")
    if not session_file.exists():
        log.error(
            "[Telegram] Session file not found: %s — the client needs a "
            "pre-authenticated session (run the login flow once locally, "
            "then keep telegram/session.session next to this project) — skipping.",
            session_file,
        )
        return

    try:
        asyncio.run(_tg_run_scrape(output_file, log))
        log.info("Telegram completed successfully.")
    except Exception as exc:
        log.exception("Telegram raised an unhandled exception: %s", exc)
    finally:
        log.info("Telegram process exiting.")


def _youtube_worker(output_folder: str) -> None:
    """
    YouTube worker — runs THREE pipelines out of the self-contained
    YOUTUBE1/ project:
      1. keywordScraper_v2.main()  → output/youtube/youtube_results_YYYYMMDD.jsonl
      2. channel_monitor_v2.main() → output/youtube/youtubeChannel_results_YYYYMMDD.jsonl
      3. video_metadata_enricher_v2.main() → no JSONL; enriches Postgres
         youtube_video_metadata rows that 1 & 2 just wrote.

    Pipelines 1 and 2 run CONCURRENTLY as threads (both are I/O-bound HTTP
    scraping with deliberate rate-limit sleeps, so real concurrency helps
    wall-clock time and the GIL isn't a bottleneck here). Pipeline 3 runs
    AFTER both finish, not concurrently with them, and is bounded by
    YOUTUBE_PIPELINE3_TIMEOUT_SECONDS so it can never block this worker
    (and therefore the whole framework) indefinitely.

    Both scraper pipelines internally hardcode the SAME filename pattern
    ("youtube_results_{date}.jsonl", dated by UTC) inside their own
    save_results_jsonl(), so patching only OUTPUT_DIR made them collide on
    one file AND file under the wrong calendar day for runs starting
    before ~05:30 IST. This patches save_results_jsonl() itself per
    pipeline (via _yt_make_jsonl_saver()) to keep them in separate,
    IST-dated files, plus no-ops insert_comments so comment data is
    JSONL-only. upsert_video_metadata is deliberately left UNPATCHED for
    1 & 2 — Pipeline 3 needs those real DB rows to have anything to
    enrich.
    """
    log = setup_logger("youtube", LOGS_DIR / "youtube.log")
    log.info("YouTube process started (PID %s).", os.getpid())

    if not YOUTUBE_DIR.exists():
        log.error("[YouTube] Project folder not found: %s — skipping.", YOUTUBE_DIR)
        return

    if not _yt_alias_package(log):
        log.error("[YouTube] Could not set up the YOUTUBE1 package — skipping all pipelines.")
        return

    out_dir = Path(output_folder)
    today_str = _yt_today_str()

    kw_count = _yt_count_config_items(YOUTUBE_DIR / "config" / "youtube_keywords.json", "keywords")
    ch_count = _yt_count_config_items(YOUTUBE_DIR / "config" / "youtube_channels.json", "channels")
    log.info(
        "[YouTube] Config loaded — %s keyword(s) configured, %s channel(s) configured. "
        "Today (Asia/Kolkata) is %s — that's the date this run's output files will be "
        "named with, regardless of what UTC date it happens to be when the request "
        "started. Pipelines 1 & 2 run in parallel and rate-limit themselves (2-6s / "
        "1-3s sleeps between requests), so a full run can take a while and won't "
        "write JSONL until it finishes — that's expected, not a hang.",
        kw_count if kw_count is not None else "unknown",
        ch_count if ch_count is not None else "unknown",
        today_str,
    )
    if kw_count == 0:
        log.warning(
            "[YouTube] youtube_keywords.json has 0 enabled keywords — Pipeline 1 "
            "WILL run but has nothing to search for and will write no output. "
            "Check %s.", YOUTUBE_DIR / "config" / "youtube_keywords.json",
        )
    if ch_count == 0:
        log.warning(
            "[YouTube] youtube_channels.json has 0 enabled channels — Pipeline 2 "
            "WILL run but has nothing to monitor and will write no output. "
            "Check %s.", YOUTUBE_DIR / "config" / "youtube_channels.json",
        )

    # ── Pipelines 1 & 2, running concurrently ──────────────────────────
    def _run_keyword_pipeline() -> None:
        _yt_run_pipeline(
            "Pipeline 1 — keywordScraper_v2 (keyword batch)",
            f"{YOUTUBE_PKG_NAME}.scripts.keywordScraper_v2",
            log,
            patches={
                "OUTPUT_DIR": out_dir,
                "insert_comments": lambda records: (0, 0),
                "save_results_jsonl": _yt_make_jsonl_saver(
                    out_dir, YOUTUBE_KEYWORD_FILE_PREFIX, log
                ),
            },
        )

    def _run_channel_pipeline() -> None:
        _yt_run_pipeline(
            "Pipeline 2 — channel_monitor_v2 (channel upload monitor)",
            f"{YOUTUBE_PKG_NAME}.scripts.channel_monitor_v2",
            log,
            patches={
                "OUTPUT_DIR": out_dir,
                "insert_comments": lambda records: (0, 0),
                "save_results_jsonl": _yt_make_jsonl_saver(
                    out_dir, YOUTUBE_CHANNEL_FILE_PREFIX, log
                ),
            },
        )

    threads = [
        threading.Thread(target=_run_keyword_pipeline, name="yt-keyword-pipeline"),
        threading.Thread(target=_run_channel_pipeline, name="yt-channel-pipeline"),
    ]
    log.info("[YouTube] Starting Pipeline 1 and Pipeline 2 in parallel...")
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    log.info("[YouTube] Pipeline 1 and Pipeline 2 both finished.")

    # Post-run visibility for 1 & 2: log exactly what's on disk now, per
    # pipeline, so "nothing extracted" is obvious in logs/youtube.log
    # rather than looking identical to "everything worked". Explicitly
    # calls out whether TODAY's (Asia/Kolkata) file exists, since that's
    # the file an operator will actually go looking for.
    for prefix, label in (
        (YOUTUBE_KEYWORD_FILE_PREFIX, "Pipeline 1 (keywords)"),
        (YOUTUBE_CHANNEL_FILE_PREFIX, "Pipeline 2 (channels)"),
    ):
        todays_file = out_dir / f"{prefix}_{today_str}.jsonl"
        if todays_file.exists():
            try:
                with open(todays_file, "r", encoding="utf-8") as f:
                    line_count = sum(1 for _ in f)
            except Exception:
                line_count = "unknown"
            log.info(
                "[YouTube] %s → today's file exists: %s (%s lines).",
                label, todays_file, line_count,
            )
        else:
            matches = sorted(out_dir.glob(f"{prefix}_*.jsonl"))
            if matches:
                log.warning(
                    "[YouTube] %s produced NO file for today (%s). Most recent "
                    "existing file is %s instead — this run likely found 0 new/"
                    "matching records rather than crashing (check the log lines "
                    "above for '%s — no records to write this run').",
                    label, todays_file.name, matches[-1].name, prefix,
                )
            else:
                log.warning(
                    "[YouTube] %s produced NO output files at all in %s.",
                    label, out_dir,
                )

    # ── Pipeline 3, run only after 1 & 2 have finished ─────────────────
    # video_metadata_enricher_v2 has no JSONL output and no OUTPUT_DIR to
    # patch — it works entirely against Postgres youtube_video_metadata,
    # draining every row Pipelines 1/2 just upserted (transcript_fetch_
    # status IS NULL) until none are left. That backlog can be large the
    # first time this runs after a gap, so it's run in a daemon thread
    # with a bounded join(): if it hasn't finished within
    # YOUTUBE_PIPELINE3_TIMEOUT_SECONDS, this worker stops waiting and
    # exits anyway rather than blocking the rest of the framework
    # forever.
    #
    # NOTE ON DAEMON THREAD LIFETIME: a daemon thread does NOT survive
    # once the process that owns it exits — Python kills daemon threads
    # abruptly the moment the interpreter shuts down, it does not let
    # them keep running "in the background" afterwards. So the timeout
    # below is a genuine cutoff: if it fires, whatever Pipeline 3 was
    # doing (mid-transcript-fetch, mid-DB-update) is abandoned, not
    # paused. It will simply resume from wherever its own state/DB
    # query leaves off on the *next* run of this worker.
    pipeline3_done = threading.Event()

    def _run_enricher_pipeline() -> None:
        try:
            _yt_run_pipeline(
                "Pipeline 3 — video_metadata_enricher_v2 (transcript/metadata enrichment)",
                f"{YOUTUBE_PKG_NAME}.scripts.video_metadata_enricher_v2",
                log,
                strip_argv=True,
            )
        finally:
            pipeline3_done.set()

    enricher_thread = threading.Thread(
        target=_run_enricher_pipeline, name="yt-enricher-pipeline", daemon=True
    )
    enricher_thread.start()

    # Heartbeat while we wait, so a long-but-healthy Pipeline 3 run is
    # visibly distinguishable in logs/youtube.log from a truly stuck one —
    # previously this worker just blocked silently on pipeline3_done.wait()
    # for up to an hour with zero log output in between, which is
    # indistinguishable from a hang and gives no signal about how close it
    # is to the YOUTUBE_PIPELINE3_TIMEOUT_SECONDS cutoff.
    heartbeat_interval = 300  # 5 minutes
    waited = 0
    finished_in_time = False
    while waited < YOUTUBE_PIPELINE3_TIMEOUT_SECONDS:
        this_wait = min(heartbeat_interval, YOUTUBE_PIPELINE3_TIMEOUT_SECONDS - waited)
        finished_in_time = pipeline3_done.wait(timeout=this_wait)
        waited += this_wait
        if finished_in_time:
            break
        log.info(
            "[YouTube] Pipeline 3 still running after %d min "
            "(timeout at %d min) — this is expected for a large backlog, "
            "not necessarily stuck. Progress detail is in %s.",
            waited // 60, YOUTUBE_PIPELINE3_TIMEOUT_SECONDS // 60,
            YOUTUBE_DIR / "logs" / "video_metadata_enricher.log",
        )

    if finished_in_time:
        log.info(
            "[YouTube] Pipeline 3 finished. Its own run details are in %s "
            "(no JSONL — it enriches Postgres rows written by Pipelines 1/2).",
            YOUTUBE_DIR / "logs" / "video_metadata_enricher.log",
        )
    else:
        log.warning(
            "[YouTube] Pipeline 3 did not finish within %d minutes — moving on "
            "so this worker (and the rest of the framework) isn't blocked. "
            "Its daemon thread is terminated the moment this process exits "
            "(daemon threads do NOT keep running in the background after "
            "process exit) — whatever it was doing is abandoned, not paused, "
            "and it will resume from its own DB state on the next run. "
            "Pipelines 1 & 2's JSONL output above is unaffected either way.",
            YOUTUBE_PIPELINE3_TIMEOUT_SECONDS // 60,
        )

    log.info("YouTube process exiting.")


# ─────────────────────────────────────────────────────────────
# AUTOMATIC INGESTION — runs once every scraper process has exited
# ─────────────────────────────────────────────────────────────
def _run_ingest_stage(log: logging.Logger) -> None:
    if not RUN_INGEST_AUTOMATICALLY:
        log.info("RUN_INGEST_AUTOMATICALLY is False — skipping automatic ingestion.")
        return

    log.info("=" * 65)
    log.info("Session complete — starting automatic ingestion into PostgreSQL...")
    log.info("=" * 65)
    try:
        import ingest  # ingest.py must live in BASE_DIR next to main.py
        summary = ingest.run_ingest(logger=log)
        log.info(
            "Ingestion finished. inserted/updated=%s errors=%s schema_warnings=%s",
            summary.get("inserted"), summary.get("errors"), summary.get("schema_warnings"),
        )
    except ModuleNotFoundError as exc:
        log.error(
            "Could not import ingest.py (%s). Make sure ingest.py is in %s.",
            exc, BASE_DIR,
        )
    except Exception as exc:
        log.exception("Automatic ingestion failed: %s", exc)
    log.info("=" * 65)


# ─────────────────────────────────────────────────────────────
# SINGLE-INSTANCE LOCK
# ─────────────────────────────────────────────────────────────
# Nothing in the framework previously stopped two invocations of main.py
# from running at once. If this is launched on a schedule (cron / Task
# Scheduler / systemd timer) at an interval shorter than a full run
# actually takes, the new invocation and the old one end up fighting over
# the same output files and — more importantly — whichever one gets
# killed (by the scheduler enforcing "only one instance", by the OS, or
# by a person manually re-running it because nothing looked like it was
# happening) gets cut off mid-pipeline. That produces exactly this
# symptom: YouTube Pipeline 3 logging "STARTED" and then nothing, over
# and over, a few minutes apart, forever, and Pipeline 2 (slower than
# Pipeline 1) never getting to the point of writing its file before the
# process is torn down.
#
# This lock makes overlapping runs impossible and — just as importantly —
# LOUD: instead of a run being silently killed/replaced, a second
# invocation while one is already active logs a clear message and exits
# immediately without touching anything.
LOCK_FILE = BASE_DIR / "main.lock"


def _acquire_lock():
    """
    Returns an open, locked file handle on success, or None if another
    instance already holds the lock. The handle must be kept open for the
    lifetime of the run (closing it releases the OS-level lock) and
    should be released via _release_lock() in a finally block.
    """
    lock_fp = open(LOCK_FILE, "w")
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock_fp.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock_fp, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock_fp.close()
        return None

    lock_fp.write(f"{os.getpid()}\n{datetime.now(ZoneInfo('Asia/Kolkata')).isoformat()}\n")
    lock_fp.flush()
    return lock_fp


def _release_lock(lock_fp) -> None:
    if lock_fp is None:
        return
    try:
        if os.name == "nt":
            import msvcrt
            lock_fp.seek(0)
            msvcrt.locking(lock_fp.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock_fp, fcntl.LOCK_UN)
    except OSError:
        pass
    finally:
        lock_fp.close()
        try:
            LOCK_FILE.unlink(missing_ok=True)
        except Exception:
            pass


# ─────────────────────────────────────────────────────────────
# MAIN ORCHESTRATOR
# ─────────────────────────────────────────────────────────────
def main() -> None:
    create_folders()
    log = setup_logger("main", LOGS_DIR / "main.log")

    lock_fp = _acquire_lock()
    if lock_fp is None:
        existing_info = ""
        try:
            existing_info = LOCK_FILE.read_text(encoding="utf-8").strip()
        except Exception:
            pass
        log.error(
            "=" * 65 + "\n"
            "Another main.py run is already in progress (lock: %s). "
            "Existing lock info: [%s]. Exiting WITHOUT starting a new run "
            "to avoid overlapping/killing an in-progress run — this is "
            "almost certainly why YouTube Pipeline 3 and the channel "
            "monitor were never completing: a new run kept starting (or "
            "was scheduled) before the previous one finished, and got in "
            "the previous one's way or was itself cut short. If this "
            "message shows up unexpectedly and no run is actually active, "
            "delete %s manually and re-run." + "\n" + "=" * 65,
            LOCK_FILE, existing_info, LOCK_FILE,
        )
        return

    run_start = time.perf_counter()
    try:
        log.info("=" * 65)
        log.info("SM Automation Framework — starting 8 platforms")
        for platform, path in OUTPUT.items():
            log.info("  %-10s → %s", platform, path)
        log.info("=" * 65)
        log.info(
            "LinkedIn batch   : %d keywords/run | state: %s",
            KEYWORDS_PER_BATCH, LINKEDIN_STATE_FILE,
        )
        log.info(
            "YouTube project  : %s (package alias: 'youtube' -> '%s')",
            YOUTUBE_DIR, YOUTUBE_PKG_NAME,
        )
        log.info(
            "YouTube pipelines: [parallel] keywordScraper_v2 -> %s_*.jsonl | "
            "channel_monitor_v2 -> %s_*.jsonl (comments JSONL-only, video "
            "metadata DB writes left on, filenames dated by Asia/Kolkata) | "
            "[then, bounded to %d min] video_metadata_enricher_v2 -> Postgres "
            "youtube_video_metadata only. JSONL output written directly to %s",
            YOUTUBE_KEYWORD_FILE_PREFIX, YOUTUBE_CHANNEL_FILE_PREFIX,
            YOUTUBE_PIPELINE3_TIMEOUT_SECONDS // 60, OUTPUT["youtube"],
        )
        log.info(
            "Pinterest output  : %s",
            OUTPUT["pinterest"] / "pinterest_posts.json",
        )
        log.info(
            "Snapchat output   : %s",
            OUTPUT["snapchat"] / "snapchat_posts.json",
        )
        log.info(
            "Telegram output   : %s | config: %s | session: %s.session",
            OUTPUT["telegram"] / "telegram_posts.json",
            TELEGRAM_CONFIG_FILE, TELEGRAM_SESSION_NAME,
        )

        sm_root = str(BASE_DIR)
        if sm_root not in sys.path:
            sys.path.insert(0, sm_root)

        workers = [
            ("Facebook",  _facebook_worker,  str(OUTPUT["facebook"])),
            ("Instagram", _instagram_worker, str(OUTPUT["instagram"])),
            ("Reddit",    _reddit_worker,    str(OUTPUT["reddit"])),
            ("LinkedIn",  _linkedin_worker,  str(OUTPUT["linkedin"])),
            ("YouTube",   _youtube_worker,   str(OUTPUT["youtube"])),
            ("Pinterest", _pinterest_worker, str(OUTPUT["pinterest"])),
            ("Snapchat",  _snapchat_worker,  str(OUTPUT["snapchat"])),
            ("Telegram",  _telegram_worker,  str(OUTPUT["telegram"])),
        ]

        processes: list[tuple[str, multiprocessing.Process]] = []

        for name, target, out_folder in workers:
            proc = multiprocessing.Process(
                target=target,
                args=(out_folder,),
                name=f"{name}Process",
                daemon=False,
            )
            proc.start()
            processes.append((name, proc))
            log.info("%s process started (PID %s).", name, proc.pid)

        for name, proc in processes:
            proc.join()
            if proc.exitcode == 0:
                log.info("%s finished cleanly (exit 0).", name)
            else:
                log.error(
                    "%s exited with code %s — see logs/%s.log for details.",
                    name, proc.exitcode, name.lower(),
                )

        log.info("All 8 platform processes exited. Framework shutting down.")
        log.info("=" * 65)

        _run_ingest_stage(log)

        elapsed_min = (time.perf_counter() - run_start) / 60
        log.info(
            "Full run complete in %.1f minutes. If this run is launched on a "
            "schedule, make sure the interval between scheduled runs is safely "
            "longer than this (including headroom for YouTube Pipeline 3, "
            "bounded at %d min) — scheduling it more often than a run actually "
            "takes is what the single-instance lock above now prevents, but "
            "it will mean runs increasingly queue up behind each other instead.",
            elapsed_min, YOUTUBE_PIPELINE3_TIMEOUT_SECONDS // 60,
        )
    finally:
        _release_lock(lock_fp)


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()