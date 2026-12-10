"""WeChat Apify Scraper Pipeline (integrated with central DB, monitor_targets, and ScraperRunLogger).

Reads enabled keywords from public.monitor_targets (seeding from config/keywords.json
if empty), executes Apify actor `dami_studio/wechat-articles-scraper` using the office
APIFY_TOKEN, saves articles into PostgreSQL (`public.wechat_posts`) as well as monthly
JSON archives + `social_media/output/WeChat/wechat_posts.json`, and streams all logs
and run summaries to `scraper_runs` and `platform_log_entries`.
"""

import argparse
import json
import logging
import os
import random
import re
import sys
import time
import traceback
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from apify_client import ApifyClient
from dotenv import load_dotenv

try:
    import psycopg2
    from psycopg2.extras import Json
except ImportError:
    psycopg2 = None
    Json = None


# ============================================================
# PROJECT PATHS
# ============================================================

ROOT = Path(__file__).resolve().parent
SOCIAL_MEDIA_ROOT = ROOT.parent

if str(SOCIAL_MEDIA_ROOT) not in sys.path:
    sys.path.insert(0, str(SOCIAL_MEDIA_ROOT))

try:
    from central_logging.scraper_run_logger import ScraperRunLogger
except Exception:
    ScraperRunLogger = None

CONFIG_DIR = ROOT / "config"
OUTPUT_DIR = ROOT / "output"
LOG_DIR = ROOT / "logs"
STORAGE_DIR = ROOT / "storage"
CENTRAL_OUTPUT_FILE = SOCIAL_MEDIA_ROOT / "output" / "WeChat" / "wechat_posts.json"
SCHEMA_SQL_FILE = SOCIAL_MEDIA_ROOT / "db_scripts" / "wechat_schema.sql"

CONFIG_FILE = CONFIG_DIR / "config.json"
KEYWORDS_FILE = CONFIG_DIR / "keywords.json"
TEST_KEYWORDS_FILE = CONFIG_DIR / "test_keywords.json"

STATE_FILE = STORAGE_DIR / "state.json"
TEST_STATE_FILE = STORAGE_DIR / "test_state.json"

PARENT_ENV_FILE = SOCIAL_MEDIA_ROOT / ".env"
ENV_FILE = ROOT / ".env"

for folder in [CONFIG_DIR, OUTPUT_DIR, LOG_DIR, STORAGE_DIR, CENTRAL_OUTPUT_FILE.parent]:
    folder.mkdir(parents=True, exist_ok=True)


# ============================================================
# DEFAULT ACTOR SETTINGS
# ============================================================

DEFAULT_ACTOR_ID = "dami_studio/wechat-articles-scraper"

DEFAULT_ACTOR_INPUT = {
    "includeContent": True,
    "includeHtml": False,
    "includeImages": True,
    "includeMarkdown": True,
    "keywords": "${KEYWORDS}",
    "maxItems": 10000,
    "maxResultsPerInput": 100,
    "mode": "search",
    "onlyNew": True,
    "publishedAfter": "2",
    "sortBy": "newest",
    "resetMonitor": False,
    "resolveArticleUrls": True,
}


# ============================================================
# TIME & TEXT HELPERS
# ============================================================

def utc_now():
    return datetime.now(timezone.utc).isoformat()


def local_now():
    return datetime.now().astimezone()


def month_folder():
    return OUTPUT_DIR / local_now().strftime("%Y-%m")


def clean_highlights(value):
    if value is None:
        return None
    return str(value).replace("\ue40a", "").replace("\ue40b", "").strip()


def parse_dt(value):
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value).strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


# ============================================================
# JSON HELPERS
# ============================================================

def load_json(path, default=None):
    path = Path(path)
    if not path.exists():
        return default
    try:
        with path.open("r", encoding="utf-8") as file:
            return json.load(file)
    except (json.JSONDecodeError, OSError):
        return default


def save_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    with temp_path.open("w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2, default=str)
    temp_path.replace(path)


# ============================================================
# LOGGING
# ============================================================

def setup_logger():
    logger = logging.getLogger("wechat_apify_pipeline")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if logger.handlers:
        return logger

    formatter = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")
    log_file = LOG_DIR / ("wechat_pipeline_" + local_now().strftime("%Y%m%d") + ".log")

    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    console_handler = logging.StreamHandler(sys.stdout)
    file_handler.setFormatter(formatter)
    console_handler.setFormatter(formatter)

    logger.addHandler(file_handler)
    logger.addHandler(console_handler)
    return logger


# ============================================================
# DATABASE HELPERS
# ============================================================

def get_db_connection():
    if psycopg2 is None:
        return None
    try:
        from db_env import ensure_db_env
        ensure_db_env()
    except Exception:
        pass

    host = os.getenv("TARGETS_DB_HOST") or os.getenv("DB_HOST")
    port = os.getenv("TARGETS_DB_PORT") or os.getenv("DB_PORT") or "5432"
    dbname = os.getenv("TARGETS_DB_NAME") or os.getenv("DB_NAME")
    user = os.getenv("TARGETS_DB_USER") or os.getenv("DB_USER")
    password = os.getenv("TARGETS_DB_PASSWORD") or os.getenv("DB_PASSWORD")

    if not all([host, dbname, user, password]):
        return None

    return psycopg2.connect(
        host=host,
        port=int(port),
        dbname=dbname,
        user=user,
        password=password,
        connect_timeout=int(os.getenv("DB_CONNECT_TIMEOUT", "10")),
    )


def ensure_wechat_table(logger):
    if not SCHEMA_SQL_FILE.exists():
        return
    conn = None
    try:
        conn = get_db_connection()
        if conn is None:
            return
        with conn.cursor() as cur:
            cur.execute(SCHEMA_SQL_FILE.read_text(encoding="utf-8"))
        conn.commit()
    except Exception as exc:
        if conn:
            conn.rollback()
        logger.warning("Could not ensure wechat_posts schema: %s", exc)
    finally:
        if conn:
            conn.close()


def load_keywords_from_file(path=KEYWORDS_FILE):
    data = load_json(path, [])
    if isinstance(data, dict):
        entries = data.get("keywords", [])
    elif isinstance(data, list):
        entries = data
    else:
        raise RuntimeError(f"Invalid keyword file format: {path}")

    keywords = []
    for entry in entries:
        if isinstance(entry, dict):
            if not entry.get("enabled", True):
                continue
            keyword = str(entry.get("keyword", "")).strip()
        elif isinstance(entry, str):
            keyword = entry.strip()
        else:
            continue
        if keyword:
            keywords.append(keyword)
    return list(dict.fromkeys(keywords))


def seed_and_load_keywords_from_db(logger, fallback_path=KEYWORDS_FILE):
    """Load enabled WeChat keywords from public.monitor_targets, seeding from config/keywords.json if empty."""
    conn = None
    try:
        conn = get_db_connection()
        if conn is None:
            logger.warning("DB credentials unavailable; loading keywords from %s", fallback_path)
            return load_keywords_from_file(fallback_path)

        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM monitor_targets WHERE platform = 'wechat' AND target_type = 'keyword'"
            )
            existing_count = cur.fetchone()[0]

            if existing_count == 0 and Path(fallback_path).exists():
                seed_kws = load_keywords_from_file(fallback_path)
                for idx, kw in enumerate(seed_kws, start=1):
                    cur.execute(
                        """
                        INSERT INTO monitor_targets (platform, target_type, value, enabled, sort_order)
                        VALUES ('wechat', 'keyword', %s, true, %s)
                        ON CONFLICT DO NOTHING
                        """,
                        (kw, idx),
                    )
                conn.commit()
                logger.info("Seeded %d WeChat keywords into monitor_targets from %s", len(seed_kws), fallback_path)

            cur.execute(
                """
                SELECT value
                FROM monitor_targets
                WHERE platform = 'wechat' AND target_type = 'keyword' AND enabled = true
                ORDER BY sort_order, id
                """
            )
            rows = [r[0].strip() for r in cur.fetchall() if r and r[0] and r[0].strip()]
            return list(dict.fromkeys(rows))
    except Exception as exc:
        logger.warning("Failed reading monitor_targets (%s); falling back to %s", exc, fallback_path)
        return load_keywords_from_file(fallback_path)
    finally:
        if conn:
            conn.close()


# ============================================================
# CONFIGURATION & STATE
# ============================================================

def load_config():
    config = load_json(CONFIG_FILE, {})
    if not isinstance(config, dict):
        raise RuntimeError("config.json must contain a JSON object.")
    apify_config = config.get("apify", config)
    if not isinstance(apify_config, dict):
        raise RuntimeError("Invalid Apify configuration.")
    return config, apify_config


def load_state(path):
    state = load_json(path, {})
    if not isinstance(state, dict):
        state = {}
    state.setdefault("next_keyword_index", 0)
    state.setdefault("batch_number", 0)
    state.setdefault("cycles", [])
    state.setdefault("errors", [])
    state.setdefault("keyword_checkpoints", [])
    return state


# ============================================================
# APIFY QUOTA & ACTOR HELPERS
# ============================================================

def check_apify_limits(token: str, logger):
    """Inspect Apify account quota so zero-credit state is visible immediately in logs."""
    url = f"https://api.apify.com/v2/users/me/limits?token={token}"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            payload = json.loads(resp.read().decode("utf-8")).get("data", {})
        limits = payload.get("limits", {})
        current = payload.get("current", {})
        max_usd = float(limits.get("maxMonthlyUsageUsd") or 0)
        used_usd = float(current.get("monthlyUsageUsd") or 0)
        remaining = max(0.0, max_usd - used_usd)
        logger.info(
            "Apify account quota: used=$%.2f / $%.2f USD (remaining=$%.2f USD)",
            used_usd,
            max_usd,
            remaining,
        )
        return used_usd, max_usd, remaining
    except Exception as exc:
        logger.warning("Could not query Apify account limits endpoint: %s", exc)
        return None, None, None


def is_apify_limit_or_auth_error(exc: Exception) -> bool:
    status = getattr(exc, "status_code", None)
    if status in (401, 402, 403, 429):
        return True
    msg = str(exc).lower()
    keywords = (
        "limit",
        "quota",
        "credit",
        "exceeded",
        "insufficient",
        "payment",
        "subscription",
        "unauthorized",
        "forbidden",
        "402",
        "403",
        "429",
    )
    return any(k in msg for k in keywords)


def render_template(value, keywords):
    if isinstance(value, dict):
        return {key: render_template(item, keywords) for key, item in value.items()}
    if isinstance(value, list):
        return [render_template(item, keywords) for item in value]
    if isinstance(value, str):
        if value == "${KEYWORDS}":
            return keywords
        if value == "${KEYWORD}":
            return keywords[0] if keywords else ""
    return value


def build_actor_input(apify_config, keywords):
    template = apify_config.get("actor_input_template", DEFAULT_ACTOR_INPUT)
    actor_input = render_template(template, keywords)
    if not isinstance(actor_input, dict):
        raise RuntimeError("Actor input template must be an object.")
    actor_input["keywords"] = keywords
    # Values set in WeChat/.env override config.json (blank / unset = keep config.json).
    def _env(name):
        value = os.getenv(name)
        return value.strip() if value and value.strip() else None
    if _env("WECHAT_PUBLISHED_AFTER_DAYS") is not None:
        actor_input["publishedAfter"] = _env("WECHAT_PUBLISHED_AFTER_DAYS")   # days back, or YYYY-MM-DD
    if _env("WECHAT_SORT_BY") is not None:
        actor_input["sortBy"] = _env("WECHAT_SORT_BY")                        # newest | relevance
    if _env("WECHAT_ONLY_NEW") is not None:
        actor_input["onlyNew"] = _env("WECHAT_ONLY_NEW").lower() in ("1", "true", "yes", "on")
    if _env("WECHAT_MAX_RESULTS_PER_KEYWORD") is not None:
        actor_input["maxResultsPerInput"] = int(_env("WECHAT_MAX_RESULTS_PER_KEYWORD"))
    if _env("WECHAT_MAX_ITEMS") is not None:
        actor_input["maxItems"] = int(_env("WECHAT_MAX_ITEMS"))
    return actor_input


def get_run_field(run, attribute, dictionary_key):
    if isinstance(run, dict):
        return run.get(dictionary_key)
    return getattr(run, attribute, None)


def execute_actor(client, actor_id, apify_config, keywords, logger):
    actor_input = build_actor_input(apify_config, keywords)
    logger.info("Starting Apify Actor run (%s) for keywords: %s", actor_id, keywords)
    logger.info(
        "Actor limits: maxItems=%s | maxResultsPerInput=%s",
        actor_input.get("maxItems"),
        actor_input.get("maxResultsPerInput"),
    )

    run = client.actor(actor_id).call(run_input=actor_input)
    if not run:
        raise RuntimeError("Apify did not return a run object.")

    run_id = get_run_field(run, "id", "id")
    dataset_id = get_run_field(run, "default_dataset_id", "defaultDatasetId")
    status = get_run_field(run, "status", "status")
    if hasattr(status, "value"):
        status = status.value
    status = str(status or "UNKNOWN").upper()

    if not dataset_id:
        raise RuntimeError(f"No dataset ID returned. Actor run: {run_id}")

    logger.info("Actor run finished | ID: %s | Status: %s", run_id, status)
    if status != "SUCCEEDED":
        raise RuntimeError(f"Actor status: {status} | Run ID: {run_id}")

    items = list(client.dataset(dataset_id).iterate_items())
    started_at = get_run_field(run, "started_at", "startedAt")
    finished_at = get_run_field(run, "finished_at", "finishedAt")

    run_summary = {
        "actorRunId": run_id,
        "datasetId": dataset_id,
        "status": status,
        "startedAt": str(started_at) if started_at else None,
        "finishedAt": str(finished_at) if finished_at else None,
        "keywords": keywords,
        "recordsReturned": len(items),
    }
    logger.info("Dataset records downloaded: %s", len(items))
    return items, run_summary


# ============================================================
# DEDUPLICATION & ATTRIBUTION
# ============================================================

def normalize_text(value):
    if value is None:
        return ""
    return str(value).strip().lower()


def normalize_article_url(value):
    if not value:
        return ""
    try:
        parsed = urlsplit(str(value).strip())
        params = dict(parse_qsl(parsed.query, keep_blank_values=True))
        stable_names = ["__biz", "mid", "idx", "sn"]
        stable_params = [(name, params[name]) for name in stable_names if name in params]
        if stable_params:
            return urlunsplit((
                parsed.scheme.lower(),
                parsed.netloc.lower(),
                parsed.path,
                urlencode(stable_params),
                "",
            )).lower()

        tracking = {
            "from", "isappinstalled", "scene", "clicktime",
            "enterid", "subscene", "chksm", "wxfrom", "wx_lazy",
        }
        clean_params = [
            (key, val)
            for key, val in parse_qsl(parsed.query, keep_blank_values=True)
            if key.lower() not in tracking
        ]
        return urlunsplit((
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            parsed.path,
            urlencode(sorted(clean_params)),
            "",
        )).lower()
    except Exception:
        return str(value).strip().lower()


def article_key(record):
    value = record.get("articleKey")
    if value:
        return "articleKey:" + normalize_text(value)

    biz = normalize_text(record.get("biz"))
    message_id = normalize_text(record.get("messageId") or record.get("mid"))
    index = normalize_text(record.get("indexInMessage") or record.get("idx"))
    if biz and message_id:
        return "wechat:" + "|".join([biz, message_id, index])

    for field in ["permanentUrl", "canonicalUrl", "articleUrl", "article_url", "url", "link"]:
        val = record.get(field)
        if val:
            return field + ":" + normalize_article_url(val)

    title = normalize_text(record.get("title"))
    account = normalize_text(
        record.get("accountName") or record.get("account") or record.get("accountWeChatId") or record.get("author")
    )
    publish_date = normalize_text(record.get("publishedAt") or record.get("publishDate") or record.get("date"))
    if title:
        return "fallback:" + "|".join([title, account, publish_date])

    return "unkeyed:" + str(uuid.uuid4())


def deduplicate(records):
    seen = set()
    result = []
    for record in records:
        if not isinstance(record, dict):
            continue
        key = article_key(record)
        if key not in seen:
            seen.add(key)
            result.append(record)
    return result


def find_keyword(record, batch_keywords):
    for field in ["query", "keyword", "searchQuery", "search_query"]:
        value = record.get(field)
        if not value:
            continue
        normalized = normalize_text(value)
        for keyword in batch_keywords:
            if normalized == normalize_text(keyword):
                return keyword
    if len(batch_keywords) == 1:
        return batch_keywords[0]
    return record.get("query") or record.get("keyword")


# ============================================================
# DATABASE INSERTION (wechat_posts)
# ============================================================

def save_posts_to_db(records, batch_keywords, source_run_id, logger):
    """Insert batch records into public.wechat_posts using ON CONFLICT (article_key) DO NOTHING.
    Returns (inserted_count, duplicate_count, per_kw_counts).
    """
    per_kw = {kw: {"found": 0, "saved": 0, "duplicates": 0} for kw in batch_keywords}
    if not records or psycopg2 is None:
        return 0, 0, per_kw

    conn = None
    inserted = 0
    duplicates = 0
    try:
        conn = get_db_connection()
        if conn is None:
            return 0, 0, per_kw

        with conn.cursor() as cur:
            for item in records:
                if not isinstance(item, dict):
                    continue
                akey = article_key(item)
                kw = find_keyword(item, batch_keywords)
                title = clean_highlights(item.get("title"))
                summary = clean_highlights(item.get("summary"))
                content_text = clean_highlights(item.get("contentText"))
                idx_msg = item.get("indexInMessage")
                try:
                    idx_msg = int(idx_msg) if idx_msg is not None else None
                except (TypeError, ValueError):
                    idx_msg = None

                cur.execute(
                    """
                    INSERT INTO wechat_posts (
                        article_key, title, summary, content_text, content_markdown,
                        keyword, account_name, account_wechat_id, account_id,
                        account_description, account_avatar_url, account_verified,
                        author, article_url, permanent_url, cover_url, read_more_url,
                        biz, message_id, index_in_message, sn,
                        ip_region, hashtags, topics, images, links,
                        image_count, link_count, video_count, character_count,
                        is_original, is_paid, published_at, scraped_at,
                        source_run_id, raw_json
                    )
                    VALUES (
                        %s, %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s,
                        %s, %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s::uuid, %s
                    )
                    ON CONFLICT (article_key) DO NOTHING
                    """,
                    (
                        akey,
                        title,
                        summary,
                        content_text,
                        item.get("contentMarkdown"),
                        kw,
                        item.get("accountName"),
                        item.get("accountWeChatId"),
                        item.get("accountId"),
                        item.get("accountDescription"),
                        item.get("accountAvatarUrl"),
                        item.get("accountVerified") if isinstance(item.get("accountVerified"), bool) else None,
                        item.get("author"),
                        item.get("articleUrl") or item.get("permanentUrl"),
                        item.get("permanentUrl"),
                        item.get("coverUrl"),
                        item.get("readMoreUrl"),
                        item.get("biz"),
                        str(item.get("messageId")) if item.get("messageId") is not None else None,
                        idx_msg,
                        item.get("sn"),
                        Json(item.get("ipRegion")) if item.get("ipRegion") is not None else None,
                        Json(item.get("hashtags") or []),
                        Json(item.get("topics") or []),
                        Json(item.get("images") or []),
                        Json(item.get("links") or []),
                        int(item.get("imageCount") or 0),
                        int(item.get("linkCount") or 0),
                        int(item.get("videoCount") or 0),
                        int(item.get("characterCount") or 0),
                        item.get("isOriginal") if isinstance(item.get("isOriginal"), bool) else None,
                        item.get("isPaid") if isinstance(item.get("isPaid"), bool) else None,
                        parse_dt(item.get("publishedAt")),
                        parse_dt(item.get("scrapedAt")),
                        str(source_run_id) if source_run_id else None,
                        Json(item),
                    ),
                )
                if cur.rowcount > 0:
                    inserted += 1
                    if kw in per_kw:
                        per_kw[kw]["found"] += 1
                        per_kw[kw]["saved"] += 1
                else:
                    duplicates += 1
                    if kw in per_kw:
                        per_kw[kw]["found"] += 1
                        per_kw[kw]["duplicates"] += 1

        conn.commit()
        logger.info("DB save to wechat_posts: inserted=%d duplicates=%d", inserted, duplicates)
        return inserted, duplicates, per_kw
    except Exception as exc:
        if conn:
            conn.rollback()
        logger.exception("Failed saving WeChat posts to DB: %s", exc)
        return 0, 0, per_kw
    finally:
        if conn:
            conn.close()


# ============================================================
# MONTHLY MASTER + BATCH + CENTRAL OUTPUT JSON
# ============================================================

def load_recovered_records(current_month_dir):
    recovered_records = []
    for recovered_file in sorted(current_month_dir.glob("axon_recovered_*.json")):
        data = load_json(recovered_file, [])
        if isinstance(data, list):
            recovered_records.extend([item for item in data if isinstance(item, dict)])
    return recovered_records


def save_monthly_data(items, keywords, batch_number, actor_run, logger):
    current_month_dir = month_folder()
    keyword_dir = current_month_dir / "by_keyword"
    batch_dir = current_month_dir / "by_batch"
    keyword_dir.mkdir(parents=True, exist_ok=True)
    batch_dir.mkdir(parents=True, exist_ok=True)

    master_file = current_month_dir / "wechat_articles.json"
    master = load_json(master_file, [])
    if not isinstance(master, list):
        master = []

    collected_at = utc_now()
    prepared = []
    for item in items:
        if not isinstance(item, dict):
            continue
        record = dict(item)
        record.setdefault("platform", "WeChat")
        record.setdefault("collectedAt", collected_at)
        existing_pipeline = record.get("_pipeline", {})
        if not isinstance(existing_pipeline, dict):
            existing_pipeline = {}
        record["_pipeline"] = {
            **existing_pipeline,
            "batchNumber": batch_number,
            "actorRunId": actor_run.get("actorRunId"),
            "batchKeywords": keywords,
        }
        prepared.append(record)

    batch_file = batch_dir / (
        f"batch_{batch_number:04d}_"
        + str(actor_run.get("actorRunId") or uuid.uuid4())
        + ".json"
    )
    save_json(batch_file, {
        "batchNumber": batch_number,
        "collectedAt": collected_at,
        "keywords": keywords,
        "actorRun": actor_run,
        "recordsReturned": len(prepared),
        "records": prepared,
    })

    recovered = load_recovered_records(current_month_dir)
    base_records = deduplicate(master + recovered)
    seen_keys = {article_key(rec) for rec in base_records if isinstance(rec, dict)}
    new_records = []
    for record in prepared:
        key = article_key(record)
        if key not in seen_keys:
            seen_keys.add(key)
            new_records.append(record)

    combined = base_records + new_records
    save_json(master_file, combined)

    # Also update social_media/output/WeChat/wechat_posts.json for main.py item counting / ingest safety-net
    save_json(CENTRAL_OUTPUT_FILE, combined)

    grouped = {}
    unassigned = []
    for record in prepared:
        keyword = find_keyword(record, keywords)
        if keyword is None:
            unassigned.append(record)
        else:
            grouped.setdefault(keyword, []).append(record)

    for keyword, recs in grouped.items():
        safe_name = re.sub(r'[<>:"/\\|?*]+', "_", keyword).strip(" .")
        keyword_file = keyword_dir / (safe_name + ".json")
        existing = load_json(keyword_file, [])
        if not isinstance(existing, list):
            existing = []
        save_json(keyword_file, deduplicate(existing + recs))

    if unassigned:
        unassigned_file = keyword_dir / "_unassigned.json"
        existing = load_json(unassigned_file, [])
        if not isinstance(existing, list):
            existing = []
        save_json(unassigned_file, deduplicate(existing + unassigned))

    logger.info("Monthly master total: %s | New unique records: %s", len(combined), len(new_records))
    return {
        "masterFile": str(master_file.relative_to(ROOT)),
        "batchFile": str(batch_file.relative_to(ROOT)),
        "recordsReturned": len(prepared),
        "newRecords": len(new_records),
        "monthlyTotal": len(combined),
        "unassignedRecords": len(unassigned),
    }


def save_run_summary(summary):
    summary_file = month_folder() / "run_summaries.json"
    summaries = load_json(summary_file, [])
    if not isinstance(summaries, list):
        summaries = []
    summaries.append(summary)
    save_json(summary_file, summaries)


# ============================================================
# COMPLETE CYCLE
# ============================================================

def collection_cycle(
    client,
    actor_id,
    apify_config,
    keywords,
    state,
    state_file,
    logger,
    run_log=None,
):
    if not keywords:
        raise RuntimeError("No enabled keywords found.")

    total_keywords = len(keywords)
    batch_size = max(
        1,
        int(os.getenv("WECHAT_KEYWORDS_PER_CYCLE", "").strip()
            or apify_config.get("keywords_per_batch", apify_config.get("keywords_per_cycle", 5))),
    )
    max_batches = int(apify_config.get("batches_per_cycle", 0) or 0)
    delay_min = float(apify_config.get("delay_between_batches_min_seconds", 10))
    delay_max = float(apify_config.get("delay_between_batches_max_seconds", 15))
    if delay_min < 0 or delay_max < delay_min:
        raise RuntimeError("Invalid batch delay settings.")

    cycle_id = run_log.run_id if run_log else str(uuid.uuid4())
    cycle_started = utc_now()
    start_index = int(state.get("next_keyword_index", 0)) % total_keywords

    processed_count = 0
    batches_executed = 0
    batch_summaries = []
    total_records = 0
    total_new_records = 0
    total_db_inserted = 0
    total_db_dups = 0
    failed_batches = 0
    fatal_error_msg = None

    logger.info("=" * 65)
    logger.info(
        "STARTING WECHAT KEYWORD CYCLE (keywords=%d, batch_size=%d, batches_per_cycle=%s)",
        total_keywords, batch_size, max_batches or "all",
    )
    logger.info("=" * 65)

    if run_log:
        run_log.set_targets_loaded(total_keywords)

    while processed_count < total_keywords and (max_batches <= 0 or batches_executed < max_batches):
        batches_executed += 1
        current_index = (start_index + processed_count) % total_keywords
        remaining = total_keywords - processed_count
        current_batch_size = min(batch_size, remaining)
        selected = [keywords[(current_index + offset) % total_keywords] for offset in range(current_batch_size)]
        batch_number = int(state.get("batch_number", 0)) + 1

        logger.info("Batch %s | %s/%s keywords processed | Keywords: %s", batch_number, processed_count, total_keywords, selected)

        if run_log:
            for kw in selected:
                run_log.target_started(kw)

        output_info = {}
        actor_runs = []
        error_message = None
        status = "FAILED"

        try:
            items, actor_summary = execute_actor(client, actor_id, apify_config, selected, logger)
            actor_runs.append(actor_summary)
            output_info = save_monthly_data(items, selected, batch_number, actor_summary, logger)
            db_ins, db_dups, per_kw = save_posts_to_db(items, selected, cycle_id, logger)

            total_records += len(items)
            total_new_records += output_info["newRecords"]
            total_db_inserted += db_ins
            total_db_dups += db_dups

            status = "ARTICLES_COLLECTED" if items else "ZERO_RESULTS"

            if run_log:
                for kw in selected:
                    kw_stat = per_kw.get(kw, {})
                    run_log.target_finished(
                        kw,
                        status="SUCCESS",
                        items_found=kw_stat.get("found", 0),
                        items_saved=kw_stat.get("saved", 0),
                        duplicates=kw_stat.get("duplicates", 0),
                    )

        except Exception as exc:
            failed_batches += 1
            error_message = f"{type(exc).__name__}: {exc}"
            is_limit = is_apify_limit_or_auth_error(exc)

            # Log clear exception + full traceback into platform_log_entries and file
            logger.exception("Apify batch %s failed (%s): %s", batch_number, "LIMIT/AUTH" if is_limit else "ERROR", error_message)

            if run_log:
                for kw in selected:
                    run_log.target_finished(kw, status="FAILED", error=error_message)

            state.setdefault("errors", []).append({
                "batchNumber": batch_number,
                "keywords": selected,
                "timestamp": utc_now(),
                "error": error_message,
            })
            state["errors"] = state["errors"][-200:]

            if is_limit:
                fatal_error_msg = error_message
                logger.error("Stopping remaining batches immediately due to Apify quota/credit/auth exception: %s", error_message)
                processed_count += len(selected)
                state["next_keyword_index"] = (start_index + processed_count) % total_keywords
                state["batch_number"] = batch_number
                state["lastBatchAt"] = utc_now()
                state["lastBatchStatus"] = "FAILED"
                save_json(state_file, state)
                break

        processed_count += len(selected)
        next_index = (start_index + processed_count) % total_keywords
        state["next_keyword_index"] = next_index
        state["batch_number"] = batch_number
        state["lastBatchAt"] = utc_now()
        state["lastBatchStatus"] = status

        batch_summary = {
            "batchNumber": batch_number,
            "keywords": selected,
            "status": status,
            "actorRuns": actor_runs,
            "recordsReturned": output_info.get("recordsReturned", 0),
            "newRecordsSaved": output_info.get("newRecords", 0),
            "monthlyTotal": output_info.get("monthlyTotal", 0),
            "output": output_info,
            "error": error_message,
            "nextKeywordIndex": next_index,
            "timestamp": utc_now(),
        }
        batch_summaries.append(batch_summary)
        state.setdefault("keyword_checkpoints", []).append(batch_summary)
        state["keyword_checkpoints"] = state["keyword_checkpoints"][-500:]
        save_json(state_file, state)

        logger.info("Batch %s finished | %s | Next index: %s", batch_number, status, next_index)

        if processed_count < total_keywords and (max_batches <= 0 or batches_executed < max_batches):
            delay = random.uniform(delay_min, delay_max)
            logger.info("Waiting %.1f seconds before next batch.", delay)
            time.sleep(delay)

    if fatal_error_msg or (failed_batches and failed_batches == len(batch_summaries)):
        cycle_status = "FAILED"
    elif failed_batches:
        cycle_status = "PARTIAL"
    else:
        cycle_status = "SUCCESS"

    summary = {
        "pipelineRunId": cycle_id,
        "startedAt": cycle_started,
        "completedAt": utc_now(),
        "status": cycle_status,
        "totalKeywords": total_keywords,
        "keywordsAttempted": processed_count,
        "totalBatches": len(batch_summaries),
        "failedBatches": failed_batches,
        "recordsReturned": total_records,
        "newRecordsSaved": total_new_records,
        "dbInserted": total_db_inserted,
        "dbDuplicates": total_db_dups,
        "fatalError": fatal_error_msg,
        "batches": batch_summaries,
        "nextKeywordIndex": state["next_keyword_index"],
    }

    state.setdefault("cycles", []).append(summary)
    state["cycles"] = state["cycles"][-200:]
    state["lastCycleAt"] = utc_now()
    state["lastCycleStatus"] = cycle_status
    save_json(state_file, state)
    save_run_summary(summary)

    logger.info("=" * 65)
    logger.info(
        "WECHAT CYCLE FINISHED | Status=%s | Records=%d | DB Inserted=%d | FailedBatches=%d",
        cycle_status, total_records, total_db_inserted, failed_batches,
    )
    logger.info("=" * 65)

    return summary


# ============================================================
# PIPELINE / ENTRYPOINT
# ============================================================

def run_pipeline(hours=None, once=False, test_three=False):
    if PARENT_ENV_FILE.exists():
        load_dotenv(PARENT_ENV_FILE, override=False)
    if ENV_FILE.exists():
        load_dotenv(ENV_FILE, override=True)

    logger = setup_logger()
    run_log = None
    ctx_token = None

    if ScraperRunLogger is not None:
        run_log = ScraperRunLogger(
            platform="wechat",
            scraper_name="wechat_apify_scraper",
            target_type="keyword",
            logs_root=SOCIAL_MEDIA_ROOT,
        )
        ctx_token = ScraperRunLogger.activate_context(run_log)
        logger.addHandler(run_log.logging_handler())

    exit_code = 0
    try:
        token = os.getenv("APIFY_TOKEN", "").strip()
        if not token:
            raise RuntimeError("APIFY_TOKEN missing. Configure it in WeChat/.env.")

        ensure_wechat_table(logger)
        config, apify_config = load_config()
        actor_id = apify_config.get("actor_id", DEFAULT_ACTOR_ID)
        interval_minutes = int(apify_config.get("interval_minutes", 60))
        monitor_hours = float(hours if hours is not None else apify_config.get("monitor_hours", 24))

        if test_three:
            keywords = load_keywords_from_file(TEST_KEYWORDS_FILE)
            state_file = TEST_STATE_FILE
            logger.info("TEST MODE: Using temporary test keyword list.")
        else:
            keywords = seed_and_load_keywords_from_db(logger, KEYWORDS_FILE)
            state_file = STATE_FILE

        if not keywords:
            raise RuntimeError("No enabled WeChat keywords found in monitor_targets or keywords.json.")

        state = load_state(state_file)
        client = ApifyClient(token)

        logger.info("WeChat Apify pipeline started | Actor=%s | Keywords=%d", actor_id, len(keywords))
        used_usd, max_usd, remaining = check_apify_limits(token, logger)
        if remaining is not None and max_usd and remaining <= 0:
            logger.warning(
                "Office Apify account has $0.00 credit remaining ($%.2f / $%.2f USD used); "
                "attempting actor call so exact Apify exception is logged.",
                used_usd,
                max_usd,
            )

        if once:
            summary = collection_cycle(
                client, actor_id, apify_config, keywords, state, state_file, logger, run_log=run_log
            )
            if run_log:
                err = summary.get("fatalError") or (
                    f"{summary['failedBatches']} batch(es) failed" if summary["failedBatches"] else None
                )
                msg = (
                    f"Run finished: {summary['status']} - {summary['dbInserted']} saved, "
                    f"{summary['dbDuplicates']} duplicates, {summary['failedBatches']} failed batch(es)."
                )
                if err:
                    msg = f"{msg} Error: {err}"
                run_log.finish_run(status=summary["status"], error=err, message=msg)
            if summary["status"] == "FAILED":
                exit_code = 1
            return exit_code

        end_time = time.monotonic() + monitor_hours * 3600
        interval_seconds = interval_minutes * 60
        last_status = "SUCCESS"
        while time.monotonic() < end_time:
            try:
                summary = collection_cycle(
                    client, actor_id, apify_config, keywords, state, state_file, logger, run_log=run_log
                )
                last_status = summary["status"]
            except Exception as exc:
                last_status = "FAILED"
                logger.exception("Unexpected cycle error: %s", exc)
            remaining_monitoring = end_time - time.monotonic()
            if remaining_monitoring <= 0:
                break
            wait_seconds = min(interval_seconds, remaining_monitoring)
            if wait_seconds > 0:
                logger.info("Next cycle starts in %.1f minutes.", wait_seconds / 60)
                time.sleep(wait_seconds)

        if run_log:
            run_log.finish_run(status=last_status)
        return 0 if last_status != "FAILED" else 1

    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
        logger.exception("WeChat Apify pipeline crashed: %s", err)
        if run_log:
            run_log.finish_run(status="FAILED", error=err, message=f"Pipeline failed: {err}")
        return 1
    finally:
        if ctx_token is not None and ScraperRunLogger is not None:
            ScraperRunLogger.reset_context(ctx_token)


def main():
    parser = argparse.ArgumentParser(description="WeChat Apify batch collector")
    parser.add_argument("--once", action="store_true", help="Run one complete keyword rotation and exit.")
    parser.add_argument("--test-three", action="store_true", help="Use config/test_keywords.json.")
    parser.add_argument("--hours", type=float, default=None, help="Monitoring duration in hours.")
    args = parser.parse_args()
    code = run_pipeline(hours=args.hours, once=args.once, test_three=args.test_three)
    sys.exit(code)


if __name__ == "__main__":
    main()
