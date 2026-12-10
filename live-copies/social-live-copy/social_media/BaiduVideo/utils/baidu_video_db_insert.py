"""
baidu_video_db_insert
=====================
Writes scraped Baidu Video posts into Postgres table `baidu_video_posts`
(schema: sql/baidu_video_tables.sql -- this module never issues CREATE TABLE).

Used by src/baidu_video_data.py, and runnable standalone to (re)load an
archive file (JSON array or JSONL):

    python utils/baidu_video_db_insert.py [path/to/archive.jsonl]

Behaviour (review 6 fixes)
--------------------------
* **One bad row can no longer poison the batch.**  Rows go in chunks, one
  multi-row INSERT per chunk in its own transaction.  If a chunk fails it is
  retried row-by-row, each row inside its own SAVEPOINT (`begin_nested`), so
  only the genuinely bad rows are lost and counted.
* **Failures are reported, not swallowed.**  The result carries the failed
  posts and a sample of error messages, and everything is logged through the
  audit logger (no print()).
* **Missing metrics are NULL, never 0.**  See common.to_number.
* **Upserts back-fill.**  A re-seen video fills in author / posted_time /
  duration etc. when they were NULL, refreshes metrics, unions the keyword
  arrays, and bumps last_seen_time.
* ``existing_urls()`` lets the caller dedupe against the DB (source of truth)
  instead of an ever-growing JSON file.

Dedupe key is video_url (UNIQUE).
"""

import json
import logging
import sys
from pathlib import Path

from sqlalchemy import (BigInteger, Column, DateTime, Float, Integer, MetaData,
                        String, Table, Text, text)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, insert as pg_insert
from sqlalchemy.sql import func

if __package__ in (None, ""):  # standalone: python utils/baidu_video_db_insert.py
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from utils.common import first, parse_duration_seconds, to_number, utcnow
from utils.date_parser import parse_published, to_naive_utc
from utils.db import PROJECT_DIR, get_engine

log = logging.getLogger("BaiduVideoScraper.db")

CHUNK_SIZE = 100

# Fields src/baidu_video_data.py adds to the actor's item.  Everything else
# in a post is "raw" and is what ends up in the raw_data JSONB column (the
# actor's item as received, without our derived fields duplicated into it).
DERIVED_FIELDS = frozenset({
    "posted_time", "posted_time_precision", "collected_time", "keyword_used",
    "category", "Platform", "keywords_matched", "categories_matched",
    "redirect_url", "duration_seconds",
})

_metadata = MetaData()
posts_table = Table(
    "baidu_video_posts", _metadata,
    Column("video_url", Text, nullable=False),
    Column("redirect_url", Text),
    Column("title", Text),
    Column("displayed_url", Text),
    Column("domain", String(255)),
    Column("source", String(255)),
    Column("author", String(255)),
    Column("thumbnail", Text),
    Column("duration", String(50)),
    Column("duration_seconds", Integer),
    Column("position", Integer),
    Column("score", Float),
    Column("view_count", BigInteger),
    Column("likes", BigInteger),
    Column("comment_count", BigInteger),
    Column("share_count", BigInteger),
    Column("keyword_used", String(255)),
    Column("category", String(255)),
    Column("keywords_matched", ARRAY(Text)),
    Column("categories_matched", ARRAY(Text)),
    Column("published_date", String(50)),
    Column("posted_time", DateTime),
    Column("posted_time_precision", String(10)),
    Column("collected_time", DateTime),
    Column("last_seen_time", DateTime),
    Column("platform", String(50)),
    Column("raw_data", JSONB),
)


def _upsert_statement(rows):
    stmt = pg_insert(posts_table).values(rows)
    ex = stmt.excluded
    t = posts_table.c

    def keep_new_else_old(col):
        return func.coalesce(getattr(ex, col.name), col)

    union_kw = text(
        "ARRAY(SELECT DISTINCT k FROM unnest("
        "baidu_video_posts.keywords_matched || EXCLUDED.keywords_matched) AS k ORDER BY k)"
    )
    union_cat = text(
        "ARRAY(SELECT DISTINCT k FROM unnest("
        "baidu_video_posts.categories_matched || EXCLUDED.categories_matched) AS k ORDER BY k)"
    )

    return stmt.on_conflict_do_update(
        index_elements=[posts_table.c.video_url],
        set_={
            # refresh: newest non-null wins
            "title": keep_new_else_old(t.title),
            "displayed_url": keep_new_else_old(t.displayed_url),
            "domain": keep_new_else_old(t.domain),
            "source": keep_new_else_old(t.source),
            "thumbnail": keep_new_else_old(t.thumbnail),   # newer expiry token
            "position": keep_new_else_old(t.position),
            "score": keep_new_else_old(t.score),
            "view_count": keep_new_else_old(t.view_count),
            "likes": keep_new_else_old(t.likes),
            "comment_count": keep_new_else_old(t.comment_count),
            "share_count": keep_new_else_old(t.share_count),
            # back-fill: only fill what is still empty
            "author": func.coalesce(t.author, ex.author),
            "duration": func.coalesce(t.duration, ex.duration),
            "duration_seconds": func.coalesce(t.duration_seconds, ex.duration_seconds),
            "redirect_url": func.coalesce(t.redirect_url, ex.redirect_url),
            "published_date": func.coalesce(t.published_date, ex.published_date),
            "posted_time": func.coalesce(t.posted_time, ex.posted_time),
            "posted_time_precision": func.coalesce(t.posted_time_precision, ex.posted_time_precision),
            # multi-keyword hits are merged, not dropped
            "keywords_matched": union_kw,
            "categories_matched": union_cat,
            "last_seen_time": ex.last_seen_time,
            "raw_data": ex.raw_data,
        },
    )


def _clean_list(values):
    seen, out = set(), []
    for v in values or []:
        if v and v not in seen:
            seen.add(v)
            out.append(v)
    return out


def _strip_nul(obj):
    """Postgres rejects NUL (0x00) in text and JSONB; drop it recursively."""
    if isinstance(obj, str):
        return obj.replace("\x00", "")
    if isinstance(obj, dict):
        return {k: _strip_nul(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_strip_nul(v) for v in obj]
    return obj


def _clip(value, limit):
    """Truncate to a VARCHAR(limit) column instead of failing the whole row."""
    if value is None:
        return None
    value = str(value).replace("\x00", "")
    return value if len(value) <= limit else value[:limit]


def build_row(post):
    """Map one post dict -> DB column dict.  Raises on unusable input."""
    url = first(post, "url", "videoUrl", "link")
    if not url:
        raise ValueError("post has no url")

    search_ts = to_naive_utc(post.get("searchTimestamp"))
    published_raw = first(post, "publishedDate", "publishTime")

    # posted_time: already parsed by the scraper, else derive it the same way
    # (single parser -- utils/date_parser.py).
    posted_dt = to_naive_utc(post.get("posted_time"))
    precision = post.get("posted_time_precision")
    if posted_dt is None and published_raw is not None:
        parsed = parse_published(published_raw, reference=search_ts)
        if parsed:
            posted_dt, precision = parsed.dt, parsed.precision

    duration = first(post, "duration")
    keywords = _clean_list(post.get("keywords_matched") or [post.get("keyword_used")])
    categories = _clean_list(post.get("categories_matched") or [post.get("category")])
    now = utcnow()

    raw = {k: v for k, v in post.items() if k not in DERIVED_FIELDS}

    return {
        "video_url": _strip_nul(url),
        "redirect_url": _strip_nul(post.get("redirect_url")),
        "title": _strip_nul(first(post, "title")),
        "displayed_url": _strip_nul(first(post, "displayedUrl")),
        "domain": _clip(first(post, "domain"), 255),
        "source": _clip(first(post, "source"), 255),
        "author": _clip(first(post, "author", "authorName", "uploader"), 255),
        "thumbnail": _strip_nul(first(post, "thumbnail")),
        "duration": _clip(duration, 50),
        "duration_seconds": parse_duration_seconds(duration),
        "position": to_number(first(post, "position")),
        "score": to_number(first(post, "score")),
        "view_count": to_number(first(post, "viewCount", "views")),
        "likes": to_number(first(post, "likes", "likeCount")),
        "comment_count": to_number(first(post, "commentCount", "comments")),
        "share_count": to_number(first(post, "shareCount", "shares")),
        "keyword_used": _clip(post.get("keyword_used") or (keywords[0] if keywords else None), 255),
        "category": _clip(post.get("category") or (categories[0] if categories else None), 255),
        "keywords_matched": [_strip_nul(k) for k in keywords],
        "categories_matched": [_strip_nul(c) for c in categories],
        "published_date": _clip(published_raw, 50),
        "posted_time": posted_dt,
        "posted_time_precision": precision if posted_dt else None,
        "collected_time": to_naive_utc(post.get("collected_time")) or now,
        "last_seen_time": now,
        "platform": _clip(post.get("Platform", "Baidu Video"), 50),
        "raw_data": _strip_nul(raw),
    }


def existing_urls(urls, chunk=1000):
    """Which of `urls` are already in baidu_video_posts?  Raises on DB error
    (the caller decides on a fallback)."""
    urls = list(urls)
    found = set()
    if not urls:
        return found
    engine = get_engine()
    with engine.connect() as conn:
        for i in range(0, len(urls), chunk):
            part = urls[i:i + chunk]
            rows = conn.execute(
                text("SELECT video_url FROM baidu_video_posts WHERE video_url = ANY(:urls)"),
                {"urls": part},
            )
            found.update(r[0] for r in rows)
    return found


def _merge_same_url(rows):
    """A multi-row INSERT .. ON CONFLICT cannot touch the same key twice, so
    collapse in-batch duplicates (merging their keyword arrays)."""
    merged = {}
    for post, row in rows:
        prev = merged.get(row["video_url"])
        if prev is None:
            merged[row["video_url"]] = (post, row)
            continue
        _, prow = prev
        prow["keywords_matched"] = _clean_list(prow["keywords_matched"] + row["keywords_matched"])
        prow["categories_matched"] = _clean_list(prow["categories_matched"] + row["categories_matched"])
        for k, v in row.items():
            if prow.get(k) is None and v is not None:
                prow[k] = v
    return list(merged.values())


def _err_text(e):
    # SQLAlchemy wraps the driver error; .orig has the useful one-liner.
    orig = getattr(e, "orig", None)
    msg = str(orig if orig is not None else e).strip().splitlines()
    return f"{type(e).__name__}: {msg[0] if msg else ''}"[:300]


def upsert_posts(posts, chunk_size=CHUNK_SIZE):
    """Upsert posts.  Never raises.

    Returns {"upserted": int, "errors": int, "skipped_no_url": int,
             "failed_posts": [post, ...], "error_samples": [str, ...]}.
    Posts in "failed_posts" were NOT stored and should be retried later.
    """
    result = {"upserted": 0, "errors": 0, "skipped_no_url": 0,
              "failed_posts": [], "error_samples": []}

    def fail(post, msg):
        result["errors"] += 1
        result["failed_posts"].append(post)
        if len(result["error_samples"]) < 10:
            result["error_samples"].append(msg)

    rows = []
    for post in posts:
        if not first(post, "url", "videoUrl", "link"):
            result["skipped_no_url"] += 1
            continue
        try:
            rows.append((post, build_row(post)))
        except Exception as e:
            log.error("[DB_ROW_BUILD] %s | url=%s", _err_text(e), post.get("url"))
            fail(post, _err_text(e))

    rows = _merge_same_url(rows)

    try:
        engine = get_engine()
    except Exception as e:
        for post, _ in rows:
            fail(post, _err_text(e))
        log.error("[DB] Cannot create engine: %s", _err_text(e))
        return result

    for i in range(0, len(rows), chunk_size):
        chunk = rows[i:i + chunk_size]
        try:
            # Fast path: one multi-row statement, own transaction.
            with engine.begin() as conn:
                conn.execute(_upsert_statement([r for _, r in chunk]))
            result["upserted"] += len(chunk)
            continue
        except Exception as batch_err:
            log.warning("[DB] Batch of %d rows failed (%s); retrying row by row with savepoints",
                        len(chunk), _err_text(batch_err))

        # Slow path: per-row SAVEPOINT inside ONE transaction.  A failed row
        # rolls back to its savepoint only; the rest are kept and committed.
        counted = []        # posts already added to result["upserted"] in this chunk
        try:
            with engine.begin() as conn:
                for post, row in chunk:
                    try:
                        with conn.begin_nested():
                            conn.execute(_upsert_statement([row]))
                        result["upserted"] += 1
                        counted.append(post)
                    except Exception as row_err:
                        log.error("[DB_ROW_ERROR] url=%s | %s", row["video_url"], _err_text(row_err))
                        fail(post, f"{row['video_url']} -> {_err_text(row_err)}")
        except Exception as conn_err:
            # Connection lost / commit failed: nothing in this chunk is safe.
            # Undo the optimistic counts for rows we had marked as upserted.
            log.error("[DB] Chunk transaction failed: %s", _err_text(conn_err))
            already_failed = {id(p) for p in result["failed_posts"]}
            counted_ids = {id(p) for p in counted}
            for post, row in chunk:
                if id(post) not in already_failed:
                    if id(post) in counted_ids:
                        result["upserted"] -= 1
                    fail(post, _err_text(conn_err))
    return result


def load_archive(path):
    """Read a JSON array or a JSONL file (tolerates bad lines)."""
    path = Path(path)
    text_ = path.read_text(encoding="utf-8").strip()
    if not text_:
        return []
    if text_.startswith("["):
        return json.loads(text_)
    out = []
    for n, line in enumerate(text_.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            log.warning("Skipping unparseable line %d in %s", n, path)
    return out


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    p = Path(sys.argv[1]) if len(sys.argv) > 1 else PROJECT_DIR / "data" / "baidu_video_posts.jsonl"
    data = load_archive(p)
    res = upsert_posts(data)
    print(f"Upserted {res['upserted']} posts ({res['errors']} errors) from {p}")
    for s in res["error_samples"]:
        print("  error:", s)