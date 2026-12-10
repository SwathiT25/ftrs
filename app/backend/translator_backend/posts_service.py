"""Posts Feed data layer -- near-verbatim port of the standalone
Social_Monitoring project's server.py (everything except its FastAPI route
decorators, which main.py now owns directly). Reads scraped social posts
from the same Postgres database (shaktidb_social) that project always used.

Config is read lazily (TD_DB_* via os.environ, populated by unified_api.py's
load_dotenv(backend/.env) at process start) -- never at import time, per this
backend's standing rule (see unified_api.py's own docstring).
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from contextlib import contextmanager
from typing import Optional

import psycopg2
import psycopg2.extras
from fastapi import HTTPException
from psycopg2 import sql
from psycopg2.pool import ThreadedConnectionPool

from .language_utils import (
    NON_LANGUAGE_LABELS,
    describe_language,
    english_sql_tokens,
    is_unknown_language,
    tokens_for_display_name,
    unknown_sql_tokens,
)
from .mixed_language_detect import detect_mixed_languages
from .platforms import PLATFORMS

logger = logging.getLogger("backend.translator.posts")

# ---------------------------------------------------------------------------
# Scraper targets -- the configured handles/keywords/channels from the
# scraper config, merged into dropdown suggestions so analysts always see
# every configured target even if no posts exist yet for that target.
# ---------------------------------------------------------------------------
_SCRAPER_TARGETS_PATH = os.path.join(os.path.dirname(__file__), "scraper_targets.json")
_SCRAPER_TARGETS_LOCK = threading.Lock()


def _load_scraper_targets():
    try:
        with open(_SCRAPER_TARGETS_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return {
            "handles": [h.lower() for h in data.get("handles", []) if isinstance(h, str)],
            "keywords": [k.lower() for k in data.get("keywords", []) if isinstance(k, str)],
            "channels": [c.lower() for c in data.get("channels", []) if isinstance(c, str)],
        }
    except Exception:
        return {"handles": [], "keywords": [], "channels": []}


_SCRAPER_TARGETS = _load_scraper_targets()


def add_custom_target(type_: str, value: str) -> bool:
    """Append a new value to scraper_targets.json and reload _SCRAPER_TARGETS.
    Returns True if added, False if it already existed. Thread-safe."""
    global _SCRAPER_TARGETS
    if type_ not in ("handles", "keywords", "channels"):
        return False
    value = value.strip()
    if not value:
        return False
    with _SCRAPER_TARGETS_LOCK:
        try:
            with open(_SCRAPER_TARGETS_PATH, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:
            data = {"handles": [], "keywords": [], "channels": []}
        existing = [v.lower() for v in data.get(type_, []) if isinstance(v, str)]
        if value.lower() in existing:
            return False
        data.setdefault(type_, []).append(value)
        with open(_SCRAPER_TARGETS_PATH, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        _SCRAPER_TARGETS = _load_scraper_targets()
    return True


def _merge_with_targets(db_rows, value_key: str, target_list: list, q: str, limit: int):
    db_values_lower = {row[value_key].lower() for row in db_rows}
    q_lower = q.lower() if q else ""
    missing = []
    for target in target_list:
        if target in db_values_lower:
            continue
        if q_lower and q_lower not in target:
            continue
        missing.append({value_key: target, "post_count": 0})
    combined = list(db_rows) + missing
    return combined[:limit]


_UNCERTAIN_LABELS = {None, "Unknown", "N/A", "Mixed languages"}
_ALL_PLATFORMS_KEY = "all"
_MAX_TEXT_PAIRS = max(len(cfg["text_pairs"]) for cfg in PLATFORMS.values())

_ALPHA_RE = re.compile(
    r"[A-Za-z"
    r"À-ɏ"
    r"Ͱ-Ͽ"
    r"Ѐ-ӿ"
    r"؀-ۿ"
    r"ऀ-ൿ"
    r"฀-໿"
    r"က-႟"
    r"぀-ヿ"
    r"一-鿿"
    r"가-힣]"
)

# ---------------------------------------------------------------------------
# DB connection pool -- lazy config, read-only session, retry/backoff on a
# historically flaky network path (same behavior as the original project).
# ---------------------------------------------------------------------------
_pool: Optional[ThreadedConnectionPool] = None
_db_available: bool = True
_db_retry_after: float = 0.0
_DB_RETRY_INTERVAL = 30


def _db_config() -> dict:
    try:
        return {
            "host": os.environ["TD_DB_HOST"],
            "port": int(os.environ["TD_DB_PORT"]),
            "user": os.environ["TD_DB_USER"],
            "password": os.environ["TD_DB_PASSWORD"],
            "dbname": os.environ["TD_DB_NAME"],
        }
    except KeyError as exc:
        raise RuntimeError(
            f"Posts Feed is not configured: missing env var {exc}. "
            "Set TD_DB_HOST/PORT/USER/PASSWORD/NAME in backend/.env."
        ) from exc


def _db_error_msg(exc: Exception) -> str:
    msg = str(exc)
    msg = re.sub(
        r'connection to server at "[^"]*",\s*port \d+\s*failed:\s*',
        "",
        msg,
        flags=re.IGNORECASE,
    )
    msg = " ".join(msg.split())
    return f"Database unreachable: connection to server failed: {msg}" if msg else "Database unreachable: connection failed"


def get_pool() -> ThreadedConnectionPool:
    global _pool
    if _pool is None:
        cfg = _db_config()
        _pool = ThreadedConnectionPool(
            1,
            20,
            host=cfg["host"],
            port=cfg["port"],
            user=cfg["user"],
            password=cfg["password"],
            dbname=cfg["dbname"],
            options="-c default_transaction_read_only=on -c statement_timeout=20000",
            connect_timeout=3,
        )
    return _pool


@contextmanager
def get_cursor():
    global _db_available, _db_retry_after
    if not _db_available and time.monotonic() < _db_retry_after:
        raise psycopg2.OperationalError("DB marked unavailable; skipping connection attempt")
    try:
        pool = get_pool()
    except Exception as e:
        _db_available = False
        _db_retry_after = time.monotonic() + _DB_RETRY_INTERVAL
        raise psycopg2.OperationalError(str(e)) from e
    conn = None
    last_err = None
    for _ in range(pool.maxconn):
        conn = pool.getconn()
        try:
            conn.set_session(readonly=True, autocommit=True)
            break
        except psycopg2.OperationalError as e:
            last_err = e
            pool.putconn(conn, close=True)
            conn = None
    if conn is None:
        _db_available = False
        _db_retry_after = time.monotonic() + _DB_RETRY_INTERVAL
        raise last_err

    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            yield cur
    except psycopg2.OperationalError:
        pool.putconn(conn, close=True)
        conn = None
        raise
    finally:
        if conn is not None:
            pool.putconn(conn)


def platform_config(platform: str) -> dict:
    cfg = PLATFORMS.get(platform)
    if not cfg:
        raise HTTPException(status_code=404, detail=f"Unknown platform '{platform}'")
    return cfg


def source_lang_col(cfg: dict) -> Optional[str]:
    return cfg["detected_col"] or cfg["language_col"]


def _lang_source_expr(cfg: dict):
    det, lang = cfg["detected_col"], cfg["language_col"]
    if det and lang:
        return sql.SQL("COALESCE(NULLIF({det}, ''), NULLIF({lang}, ''))").format(
            det=sql.Identifier(det), lang=sql.Identifier(lang)
        )
    if det or lang:
        return sql.Identifier(det or lang)
    return None


# ---------------------------------------------------------------------------
# Twitter/X truncated-retweet resolution
# ---------------------------------------------------------------------------
_RT_TRUNCATED_RE = re.compile(r"^RT @(\w+):\s*(.+)…\s*$", re.DOTALL)


def build_retweet_cache(cur, raw_texts: list) -> dict:
    cache = {}
    candidates = []
    for raw_text in raw_texts:
        if not raw_text or not raw_text.rstrip().endswith("…"):
            continue
        m = _RT_TRUNCATED_RE.match(raw_text.strip())
        if not m:
            continue
        author, snippet = m.group(1), m.group(2).strip()
        if len(snippet) < 20:
            continue
        candidates.append((raw_text, author, snippet[:60]))

    if not candidates:
        return cache

    clauses = []
    params = []
    for _, author, prefix in candidates:
        clauses.append("(author_username = %s AND text LIKE %s)")
        params.extend([author, prefix + "%"])

    cur.execute(
        f"SELECT author_username, text, translated_text FROM twitter_posts "
        f"WHERE {' OR '.join(clauses)} ORDER BY LENGTH(text) DESC",
        params,
    )
    rows = cur.fetchall()
    best = {}
    for r in rows:
        key = r["author_username"]
        if key not in best or len(r["text"]) > len(best[key]["text"]):
            best[key] = r

    for raw_text, author, prefix in candidates:
        if author in best:
            r = best[author]
            if r["text"].startswith(prefix):
                cache[raw_text] = (r["text"], r["translated_text"])
    return cache


def resolve_truncated_retweet(cur, raw_text: str):
    if not raw_text or not raw_text.rstrip().endswith("…"):
        return None
    m = _RT_TRUNCATED_RE.match(raw_text.strip())
    if not m:
        return None
    author, snippet = m.group(1), m.group(2).strip()
    if len(snippet) < 20:
        return None
    prefix = snippet[:60]
    cur.execute(
        "SELECT text, translated_text FROM twitter_posts "
        "WHERE author_username = %s AND text LIKE %s "
        "ORDER BY LENGTH(text) DESC LIMIT 1",
        (author, prefix + "%"),
    )
    match = cur.fetchone()
    if not match:
        return None
    return match["text"], match["translated_text"]


# ---------------------------------------------------------------------------
# Language-corrected pagination
# ---------------------------------------------------------------------------
_LANG_CORRECTION_INITIAL_BATCH = 60
_LANG_CORRECTION_MAX_SCANNED = 1000

_INVALID_TRANS_NOISE_RE = re.compile(
    r"https?://\S+"
    r"|@\w+"
    r"|#\S+"
    r"|\bRetweet\b[^\n]*"
    r"|\bRT\b"
    r"|[\\/<>|\[\]{}]"
    r"|\bID\d+\b"
    r"|\b\d+\b"
    r"|[:\-–—]+",
    re.IGNORECASE,
)

_MIN_TRANSLATION_WORDS = 3


def _is_valid_translation(val) -> bool:
    if not val:
        return False
    cleaned = _INVALID_TRANS_NOISE_RE.sub(" ", str(val)).strip()
    if " ".join(cleaned.split()).casefold() == "translation in progress":
        return False
    words = [w for w in re.split(r"\s+", cleaned) if re.search(r"[A-Za-z]{2,}", w)]
    return len(words) >= _MIN_TRANSLATION_WORDS


def _has_completed_translations(post: dict) -> bool:
    text_pairs = [text for text in post.get("texts", []) if text.get("raw")]
    return bool(text_pairs) and all(_is_valid_translation(text.get("translated")) for text in text_pairs)


def _is_ready_for_feed(post: dict) -> bool:
    if not post.get("has_meaningful_text"):
        return False
    if post.get("is_english"):
        return True
    return _has_completed_translations(post)


def _is_unwanted_unknown_post(post: dict) -> bool:
    if post.get("platform") != "baidu_tieba":
        if is_unknown_language(post.get("detected_language")):
            return True
        if is_unknown_language(post.get("language")):
            return True
    if post.get("language_display") in ("Unknown", "N/A", "Emoji / Symbols", None):
        return True
    return False


def collect_lang_corrected_posts(fetch_rows, build_post, lang: str, limit: int, offset: int) -> list:
    if lang not in ("english", "non_english"):
        collected = []
        batch_size = max(limit, _LANG_CORRECTION_INITIAL_BATCH)
        batch_offset = offset
        scanned = 0

        while len(collected) < limit and scanned < _LANG_CORRECTION_MAX_SCANNED:
            rows = fetch_rows(batch_size, batch_offset)
            if not rows:
                break
            for row in rows:
                post = build_post(row)
                if _is_ready_for_feed(post):
                    collected.append(post)
                    if len(collected) >= limit:
                        break
            scanned += len(rows)
            batch_offset += len(rows)
            if len(rows) < batch_size:
                break
            batch_size = min(batch_size * 2, 400)

        return collected[:limit]

    collected = []
    batch_size = _LANG_CORRECTION_INITIAL_BATCH
    batch_offset = offset
    scanned = 0

    while len(collected) < limit and scanned < _LANG_CORRECTION_MAX_SCANNED:
        rows = fetch_rows(batch_size, batch_offset)
        if not rows:
            break
        for row in rows:
            post = build_post(row)
            if _is_unwanted_unknown_post(post):
                continue
            if not post.get("has_meaningful_text", True):
                continue
            if lang == "english":
                if post["is_english"]:
                    collected.append(post)
                    if len(collected) >= limit:
                        break
            elif lang == "non_english":
                if not post["is_english"] and _has_completed_translations(post):
                    collected.append(post)
                    if len(collected) >= limit:
                        break
        scanned += len(rows)
        batch_offset += len(rows)
        if len(rows) < batch_size:
            break
        batch_size = min(batch_size * 2, 400)

    return collected[:limit]


def build_post_from_row(cur, platform_key: str, cfg: dict, row: dict, rt_cache: dict = None) -> dict:
    texts = []
    for i, pair in enumerate(cfg["text_pairs"]):
        raw_val = row.get(f"raw_{i}")
        translated_val = row.get(f"translated_{i}")
        resolved_from_original = False
        if raw_val and platform_key == "twitter":
            if rt_cache is not None:
                resolved = rt_cache.get(raw_val)
            else:
                resolved = resolve_truncated_retweet(cur, raw_val)
            if resolved:
                raw_val, translated_val = resolved
                resolved_from_original = True
        if raw_val:
            texts.append(
                {
                    "label": pair["label"],
                    "raw": raw_val,
                    "translated": translated_val,
                    "resolved_from_original": resolved_from_original,
                }
            )

    source_raw = row["detected_language"] or row["language"]
    language_display, is_english = describe_language(source_raw)

    combined_raw = " ".join(t["raw"] for t in texts if t.get("raw"))
    has_meaningful_text = bool(_ALPHA_RE.search(combined_raw)) if combined_raw else False

    if not is_english and combined_raw:
        has_native_script = bool(
            re.search(
                r"[Ͱ-ϿЀ-ӿ԰-֏֐-׿؀-ۿऀ-ൿ฀-໿ༀ-࿿က-႟぀-ヿ一-鿿가-힣]",
                combined_raw,
            )
        )
        if not has_native_script:
            detected = detect_mixed_languages(combined_raw)
            if detected == ["English"]:
                language_display = "English"
                is_english = True
            elif detected:
                language_display = " + ".join(detected)
                is_english = False

    if language_display in _UNCERTAIN_LABELS:
        if combined_raw:
            detected = detect_mixed_languages(combined_raw)
            if detected:
                language_display = " + ".join(detected)
                is_english = detected == ["English"]
            else:
                language_display = "N/A"
                is_english = False
        else:
            language_display = "N/A"
            is_english = False

    return {
        "id": row["id"],
        "platform": platform_key,
        "platform_label": cfg["label"],
        "handle": row["handle"],
        "handle_label": row["handle_label"],
        "keyword": row["keyword"],
        "channel": row["channel"],
        "language": row["language"],
        "detected_language": row["detected_language"],
        "language_display": language_display,
        "is_english": is_english,
        "has_meaningful_text": has_meaningful_text,
        "posted_at": row["posted_at"],
        "url": row["url"],
        "texts": texts,
    }


def _platform_select_cols(cfg: dict, pad_to: Optional[int] = None, with_platform_literal: bool = False):
    cols = [sql.SQL("{}::text AS id").format(sql.Identifier(cfg["id_col"]))]
    if with_platform_literal:
        cols.append(sql.SQL("%s AS platform"))

    cols.append(sql.SQL("{} AS handle").format(sql.Identifier(cfg["handle_col"])))
    cols.append(
        sql.SQL("{} AS handle_label").format(sql.Identifier(cfg["handle_label"]))
        if cfg["handle_label"]
        else sql.SQL("NULL AS handle_label")
    )
    cols.append(
        sql.SQL("{} AS keyword").format(sql.Identifier(cfg["keyword_col"]))
        if cfg["keyword_col"]
        else sql.SQL("NULL AS keyword")
    )
    cols.append(
        sql.SQL("{} AS channel").format(sql.Identifier(cfg["channel_col"]))
        if cfg["channel_col"]
        else sql.SQL("NULL AS channel")
    )
    cols.append(
        sql.SQL("{} AS language").format(sql.Identifier(cfg["language_col"]))
        if cfg["language_col"]
        else sql.SQL("NULL AS language")
    )
    cols.append(
        sql.SQL("{} AS detected_language").format(sql.Identifier(cfg["detected_col"]))
        if cfg["detected_col"]
        else sql.SQL("NULL AS detected_language")
    )
    posted_at_expr = sql.SQL("{} AS posted_at").format(sql.Identifier(cfg["posted_at_col"]))
    if pad_to is not None:
        posted_at_expr = sql.SQL("{}::timestamptz AS posted_at").format(sql.Identifier(cfg["posted_at_col"]))
    cols.append(posted_at_expr)
    cols.append(
        sql.SQL("{} AS url").format(sql.Identifier(cfg["url_col"]))
        if cfg["url_col"]
        else sql.SQL("NULL AS url")
    )

    pair_count = pad_to if pad_to is not None else len(cfg["text_pairs"])
    for i in range(pair_count):
        if i < len(cfg["text_pairs"]):
            pair = cfg["text_pairs"][i]
            cols.append(sql.SQL("{} AS raw_{}").format(sql.Identifier(pair["raw"]), sql.Literal(i)))
            cols.append(
                sql.SQL("{} AS translated_{}").format(sql.Identifier(pair["translated"]), sql.Literal(i))
                if pair["translated"]
                else sql.SQL("NULL AS translated_{}").format(sql.Literal(i))
            )
        else:
            cols.append(sql.SQL("NULL AS raw_{}").format(sql.Literal(i)))
            cols.append(sql.SQL("NULL AS translated_{}").format(sql.Literal(i)))

    return cols


def _common_where(cfg: dict, keywords, search, date_from, date_to, lang):
    clauses = [sql.SQL("TRUE")]
    params: list = []

    if keywords:
        keyword_list = [k.strip() for k in keywords.split(",") if k.strip()]
        if keyword_list:
            kw_clauses = []
            if cfg.get("keyword_col"):
                kw_clauses.append(sql.SQL("lower({}) = ANY(%s)").format(sql.Identifier(cfg["keyword_col"])))
                params.append([k.lower() for k in keyword_list])
                for kw in keyword_list:
                    kw_clean = kw.replace("@", "").strip()
                    if kw_clean:
                        kw_clauses.append(sql.SQL("{} ~* %s").format(sql.Identifier(cfg["keyword_col"])))
                        params.append(rf"\m{re.escape(kw_clean)}\M")
            else:
                for kw in keyword_list:
                    kw_clean = kw.replace("@", "").strip()
                    if not kw_clean:
                        continue
                    kw_pattern = rf"\m{re.escape(kw_clean)}\M"
                    if cfg.get("handle_col"):
                        kw_clauses.append(sql.SQL("{} ~* %s").format(sql.Identifier(cfg["handle_col"])))
                        params.append(kw_pattern)
                    if cfg.get("handle_label"):
                        kw_clauses.append(sql.SQL("{} ~* %s").format(sql.Identifier(cfg["handle_label"])))
                        params.append(kw_pattern)
                    for pair in cfg["text_pairs"]:
                        kw_clauses.append(sql.SQL("{} ~* %s").format(sql.Identifier(pair["raw"])))
                        params.append(kw_pattern)
                        if pair["translated"]:
                            kw_clauses.append(sql.SQL("{} ~* %s").format(sql.Identifier(pair["translated"])))
                            params.append(kw_pattern)
            if kw_clauses:
                clauses.append(sql.SQL("(") + sql.SQL(" OR ").join(kw_clauses) + sql.SQL(")"))

    if search:
        if cfg.get("text_search_col"):
            clauses.append(
                sql.SQL("{} @@ plainto_tsquery('english', %s)").format(sql.Identifier(cfg["text_search_col"]))
            )
            params.append(search)
        else:
            search_ors = []
            search_pattern = rf"\m{re.escape(search.strip())}\M"
            for pair in cfg["text_pairs"]:
                search_ors.append(sql.SQL("{} ~* %s").format(sql.Identifier(pair["raw"])))
                params.append(search_pattern)
                if pair["translated"]:
                    search_ors.append(sql.SQL("{} ~* %s").format(sql.Identifier(pair["translated"])))
                    params.append(search_pattern)
            if search_ors:
                clauses.append(sql.SQL("(") + sql.SQL(" OR ").join(search_ors) + sql.SQL(")"))

    _IST_OFFSET = "+05:30"

    if date_from:
        if re.match(r"^\d{4}-\d{2}-\d{2}$", date_from.strip()):
            date_from_val = f"{date_from.strip()} 00:00:00{_IST_OFFSET}"
        else:
            date_from_val = date_from
        clauses.append(sql.SQL("{} >= %s").format(sql.Identifier(cfg["posted_at_col"])))
        params.append(date_from_val)

    if date_to:
        if re.match(r"^\d{4}-\d{2}-\d{2}$", date_to.strip()):
            date_to_val = f"{date_to.strip()} 23:59:59{_IST_OFFSET}"
        else:
            date_to_val = date_to
        clauses.append(sql.SQL("{} <= %s").format(sql.Identifier(cfg["posted_at_col"])))
        params.append(date_to_val)

    lang_expr = _lang_source_expr(cfg)
    det_col = cfg.get("detected_col")

    if lang in ("non_english", "english"):
        unknown_tokens = unknown_sql_tokens()
        if det_col:
            clauses.append(
                sql.SQL(
                    "(trim(coalesce({col}, '')) = '' OR ("
                    "NOT (lower(trim({col})) = ANY(%s)) "
                    "AND trim({col}) !~* '^q[a-z]{{2}}$'"
                    "))"
                ).format(col=sql.Identifier(det_col))
            )
            params.append(unknown_tokens)

        if cfg.get("language_col"):
            clauses.append(
                sql.SQL(
                    "(trim(coalesce({col}, '')) = '' OR ("
                    "NOT (lower(trim({col})) = ANY(%s)) "
                    "AND trim({col}) !~* '^q[a-z]{{2}}$'"
                    "))"
                ).format(col=sql.Identifier(cfg["language_col"]))
            )
            params.append(unknown_tokens)

    if lang == "non_english" and det_col:
        det_ident = sql.Identifier(det_col)
        clauses.append(sql.SQL("trim(coalesce({col}, '')) <> ''").format(col=det_ident))
        clauses.append(sql.SQL("NOT (lower(trim(coalesce({col}, ''))) = ANY(%s))").format(col=det_ident))
        params.append(english_sql_tokens())
    elif lang == "english" and lang_expr is not None:
        not_empty_expr = sql.SQL("trim(coalesce({col}, '')) <> ''").format(col=lang_expr)
        clauses.append(not_empty_expr)
        clauses.append(sql.SQL("lower(trim(coalesce({col}, ''))) = ANY(%s)").format(col=lang_expr))
        params.append(english_sql_tokens())
    elif lang not in ("all", "") and lang_expr is not None:
        # A specific language from get_social_languages()'s dropdown, e.g.
        # "tamil". Match every raw DB spelling describe_language() folds into
        # that display name -- same approach as news_service.py's own
        # get_news_posts language filter.
        tokens = tokens_for_display_name(lang)
        if tokens:
            clauses.append(sql.SQL("lower(trim(coalesce({col}, ''))) = ANY(%s)").format(col=lang_expr))
            params.append(tokens)
        # An unrecognized value falls through with no language filter applied
        # (same as "all") rather than silently matching zero rows.

    return clauses, params


def _build_all_platforms_branches(keywords, search, date_from, date_to, lang):
    branches = []
    all_params = []
    for key, cfg in PLATFORMS.items():
        if keywords and not cfg["keyword_col"]:
            continue
        if search and not cfg["text_pairs"]:
            continue

        cols = _platform_select_cols(cfg, pad_to=_MAX_TEXT_PAIRS, with_platform_literal=True)
        where_clauses, where_params = _common_where(cfg, keywords, search, date_from, date_to, lang)

        branch_sql = sql.SQL("SELECT {cols} FROM {table} WHERE {where}").format(
            cols=sql.SQL(", ").join(cols),
            table=sql.Identifier(cfg["table"]),
            where=sql.SQL(" AND ").join(where_clauses),
        )
        branches.append(branch_sql)
        all_params.extend([key] + where_params)

    return branches, all_params


# ---------------------------------------------------------------------------
# Public functions -- called directly by translator_backend/main.py's routes.
# ---------------------------------------------------------------------------

def list_platforms():
    all_entry = {
        "key": _ALL_PLATFORMS_KEY,
        "label": "All platforms",
        "handle_field_label": None,
        "has_handle": False,
        "has_keyword": True,
        "has_channel": False,
        "channel_field_label": None,
        "has_language": True,
        "has_url": True,
        "text_labels": [],
    }
    return [
        {
            "key": key,
            "label": cfg["label"],
            "handle_field_label": cfg["handle_field_label"],
            "has_handle": cfg.get("has_handle", True),
            "has_keyword": cfg["keyword_col"] is not None,
            "has_channel": cfg["channel_col"] is not None and not cfg.get("hide_channel_filter", False),
            "channel_field_label": cfg["channel_field_label"],
            "has_language": source_lang_col(cfg) is not None or cfg.get("filter_language_from_text", False),
            "has_url": cfg["url_col"] is not None,
            "text_labels": [p["label"] for p in cfg["text_pairs"]],
        }
        for key, cfg in PLATFORMS.items()
    ] + [all_entry]


def get_handles(platform: str, q: str = "", limit: int = 20):
    if platform == _ALL_PLATFORMS_KEY:
        return []
    cfg = platform_config(platform)
    limit = max(1, min(limit, 50))
    handle_col = sql.Identifier(cfg["handle_col"])
    table = sql.Identifier(cfg["table"])

    query = sql.SQL(
        "SELECT {handle} AS handle, COUNT(*) AS post_count "
        "FROM {table} WHERE {handle} IS NOT NULL AND {handle} <> '' "
    ).format(handle=handle_col, table=table)

    params: list = []
    if q:
        q = q.lstrip("@")
        query += sql.SQL(" AND {handle} ILIKE %s ").format(handle=handle_col)
        params.append(f"%{q}%")

    query += sql.SQL(" GROUP BY {handle} ORDER BY post_count DESC LIMIT %s").format(handle=handle_col)
    params.append(limit)

    try:
        with get_cursor() as cur:
            cur.execute(query, params)
            db_rows = cur.fetchall()
    except Exception:
        db_rows = []

    return _merge_with_targets(db_rows, "handle", _SCRAPER_TARGETS["handles"], q, limit)


def get_keywords(platform: str, q: str = "", limit: int = 20):
    limit = max(1, min(limit, 50))

    if platform == _ALL_PLATFORMS_KEY:
        branches = []
        params: list = []
        for cfg in PLATFORMS.values():
            if cfg["keyword_col"] is None:
                continue
            keyword_col = sql.Identifier(cfg["keyword_col"])
            table = sql.Identifier(cfg["table"])
            branch = sql.SQL(
                "SELECT {keyword} AS keyword, COUNT(*) AS post_count FROM {table} "
                "WHERE {keyword} IS NOT NULL AND {keyword} <> ''"
            ).format(keyword=keyword_col, table=table)
            if q:
                branch += sql.SQL(" AND {keyword} ILIKE %s").format(keyword=keyword_col)
                params.append(f"%{q}%")
            branch += sql.SQL(" GROUP BY {keyword}").format(keyword=keyword_col)
            branches.append(branch)

        combined = sql.SQL(" UNION ALL ").join(branches)
        query = sql.SQL(
            "SELECT keyword, SUM(post_count) AS post_count FROM ({inner}) AS kw "
            "GROUP BY keyword ORDER BY post_count DESC LIMIT %s"
        ).format(inner=combined)
        params.append(limit)

        try:
            with get_cursor() as cur:
                cur.execute(query, params)
                db_rows = cur.fetchall()
        except Exception:
            db_rows = []
        return _merge_with_targets(db_rows, "keyword", _SCRAPER_TARGETS["keywords"], q, limit)

    cfg = platform_config(platform)
    if cfg["keyword_col"] is None:
        return []
    keyword_col = sql.Identifier(cfg["keyword_col"])
    table = sql.Identifier(cfg["table"])

    query = sql.SQL(
        "SELECT {keyword} AS keyword, COUNT(*) AS post_count "
        "FROM {table} WHERE {keyword} IS NOT NULL AND {keyword} <> '' "
    ).format(keyword=keyword_col, table=table)

    params: list = []
    if q:
        query += sql.SQL(" AND {keyword} ILIKE %s ").format(keyword=keyword_col)
        params.append(f"%{q}%")

    query += sql.SQL(" GROUP BY {keyword} ORDER BY post_count DESC LIMIT %s").format(keyword=keyword_col)
    params.append(limit)

    try:
        with get_cursor() as cur:
            cur.execute(query, params)
            db_rows = cur.fetchall()
    except Exception:
        db_rows = []
    return _merge_with_targets(db_rows, "keyword", _SCRAPER_TARGETS["keywords"], q, limit)


def get_social_languages(platform: str):
    """Distinct languages actually present in the data (never hardcoded),
    same approach as news_service.py's get_news_languages. Raw values are
    messy (ISO codes, full names, typos), so this groups by the same
    describe_language() display name shown per-post, merging e.g. "ta" and
    "tamil" into one "Tamil" option."""
    exclude = english_sql_tokens() + unknown_sql_tokens()

    if platform == _ALL_PLATFORMS_KEY:
        branches = []
        for cfg in PLATFORMS.values():
            lang_expr = _lang_source_expr(cfg)
            if lang_expr is None:
                continue
            branches.append(
                sql.SQL("SELECT {expr} AS raw FROM {table} WHERE trim(coalesce({expr}, '')) <> ''").format(
                    expr=lang_expr, table=sql.Identifier(cfg["table"])
                )
            )
        if not branches:
            return []
        query = sql.SQL(
            "SELECT lower(trim(raw)) AS raw, COUNT(*) AS post_count FROM ({inner}) AS all_langs "
            "WHERE lower(trim(raw)) <> ALL(%s) GROUP BY 1"
        ).format(inner=sql.SQL(" UNION ALL ").join(branches))
        params = [exclude]
    else:
        cfg = platform_config(platform)
        lang_expr = _lang_source_expr(cfg)
        if lang_expr is None:
            return []
        query = sql.SQL(
            "SELECT lower(trim({expr})) AS raw, COUNT(*) AS post_count FROM {table} "
            "WHERE trim(coalesce({expr}, '')) <> '' AND lower(trim({expr})) <> ALL(%s) "
            "GROUP BY 1"
        ).format(expr=lang_expr, table=sql.Identifier(cfg["table"]))
        params = [exclude]

    try:
        with get_cursor() as cur:
            cur.execute(query, params)
            rows = cur.fetchall()
    except Exception:
        rows = []  # DB unreachable or table empty -- safe empty result, not an error

    totals: dict[str, int] = {}
    for row in rows:
        display_name, is_english = describe_language(row["raw"])
        if not display_name or is_english or display_name in NON_LANGUAGE_LABELS:
            continue
        totals[display_name] = totals.get(display_name, 0) + row["post_count"]

    items = sorted(totals.items(), key=lambda item: (-item[1], item[0]))
    return [
        {"value": name.lower(), "label": name, "post_count": count}
        for name, count in items
    ]


def get_channels(platform: str, q: str = "", limit: int = 20):
    if platform == _ALL_PLATFORMS_KEY:
        return []
    cfg = platform_config(platform)
    if cfg["channel_col"] is None:
        return []
    limit = max(1, min(limit, 50))
    channel_col = sql.Identifier(cfg["channel_col"])
    table = sql.Identifier(cfg["table"])

    query = sql.SQL(
        "SELECT {channel} AS channel, COUNT(*) AS post_count "
        "FROM {table} WHERE {channel} IS NOT NULL AND {channel} <> '' "
    ).format(channel=channel_col, table=table)

    params: list = []
    if q:
        query += sql.SQL(" AND {channel} ILIKE %s ").format(channel=channel_col)
        params.append(f"%{q}%")

    query += sql.SQL(" GROUP BY {channel} ORDER BY post_count DESC LIMIT %s").format(channel=channel_col)
    params.append(limit)

    try:
        with get_cursor() as cur:
            cur.execute(query, params)
            db_rows = cur.fetchall()
    except Exception:
        db_rows = []
    return _merge_with_targets(db_rows, "channel", _SCRAPER_TARGETS["channels"], q, limit)


def get_posts(
    platform: str,
    handles: Optional[str] = None,
    keywords: Optional[str] = None,
    channels: Optional[str] = None,
    search: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    lang: str = "non_english",
    limit: int = 25,
    offset: int = 0,
):
    limit = max(1, min(limit, 100))

    if platform == _ALL_PLATFORMS_KEY:
        branches, params = _build_all_platforms_branches(keywords, search, date_from, date_to, lang)
        if not branches:
            return {"total": 0, "limit": limit, "offset": offset, "posts": []}

        combined = sql.SQL(" UNION ALL ").join(branches)
        count_query = sql.SQL("SELECT COUNT(*) AS total FROM ({inner}) AS all_posts").format(inner=combined)
        data_query = sql.SQL(
            "SELECT * FROM ({inner}) AS all_posts ORDER BY posted_at DESC NULLS LAST LIMIT %s OFFSET %s"
        ).format(inner=combined)

        try:
            with get_cursor() as cur:
                cur.execute(count_query, params)
                total = cur.fetchone()["total"]

                rt_cache = {}

                def fetch_batch(batch_limit, batch_offset):
                    cur.execute(data_query, params + [batch_limit, batch_offset])
                    batch = cur.fetchall()
                    if batch and any(r.get("platform") == "twitter" for r in batch):
                        rts = [r.get("raw_0") for r in batch if r.get("platform") == "twitter"]
                        rt_cache.update(build_retweet_cache(cur, rts))
                    return batch

                def build_post(r):
                    return build_post_from_row(cur, r["platform"], PLATFORMS[r["platform"]], r, rt_cache)

                posts = collect_lang_corrected_posts(fetch_batch, build_post, lang, limit, offset)

        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(status_code=503, detail=_db_error_msg(e))

        return {"total": total, "limit": limit, "offset": offset, "posts": posts}

    cfg = platform_config(platform)
    table = sql.Identifier(cfg["table"])

    select_cols = _platform_select_cols(cfg)
    where_clauses, params = _common_where(cfg, keywords, search, date_from, date_to, lang)

    if handles:
        handle_list = [h.strip().lstrip("@") for h in handles.split(",") if h.strip()]
        if handle_list:
            where_clauses.append(sql.SQL("{} = ANY(%s)").format(sql.Identifier(cfg["handle_col"])))
            params.append(handle_list)

    if channels and cfg["channel_col"]:
        channel_list = [c.strip() for c in channels.split(",") if c.strip()]
        if channel_list:
            where_clauses.append(sql.SQL("{} = ANY(%s)").format(sql.Identifier(cfg["channel_col"])))
            params.append(channel_list)

    where_sql = sql.SQL(" AND ").join(where_clauses)

    count_query = sql.SQL("SELECT COUNT(*) AS total FROM {table} WHERE {where}").format(table=table, where=where_sql)

    data_query = sql.SQL(
        "SELECT {cols} FROM {table} WHERE {where} ORDER BY {order} DESC NULLS LAST LIMIT %s OFFSET %s"
    ).format(
        cols=sql.SQL(", ").join(select_cols),
        table=table,
        where=where_sql,
        order=sql.Identifier(cfg["posted_at_col"]),
    )

    try:
        with get_cursor() as cur:
            cur.execute(count_query, params)
            total = cur.fetchone()["total"]

            rt_cache = {}

            def fetch_batch(batch_limit, batch_offset):
                cur.execute(data_query, params + [batch_limit, batch_offset])
                batch = cur.fetchall()
                if platform == "twitter" and batch:
                    rts = [r.get("raw_0") for r in batch]
                    rt_cache.update(build_retweet_cache(cur, rts))
                return batch

            def build_post(r):
                return build_post_from_row(cur, platform, cfg, r, rt_cache)

            posts = collect_lang_corrected_posts(fetch_batch, build_post, lang, limit, offset)
            if len(posts) < limit:
                total = min(total, offset + len(posts))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=503, detail=_db_error_msg(e))

    return {"total": total, "limit": limit, "offset": offset, "posts": posts}
