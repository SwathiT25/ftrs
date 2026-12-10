"""PostgreSQL storage: x_crawler_posts and x_crawler_profiles only.

Posts AND replies/comments go into x_crawler_posts:
    content_type     'post' | 'reply' | 'repost'
    is_reply         true for replies
    parent_tweet_id  the tweet this one replies to
    conversation_id  id of the root post
Columns this crawler doesn't own (embedding, text_search, ner_entities, translated_text,
detected_language, ...) are never written, so other pipelines keep owning them.
"""
import json
import logging
import os
import re

import psycopg2
from psycopg2.extras import Json
# from psycopg2.extras import Json

log = logging.getLogger(__name__)

TABLE = "x_posts"
PROFILE_TABLE = "x_profiles"
PROFILE_STATUS_NEW = "active"

CT_POST, CT_REPLY, CT_REPOST = "post", "reply", "repost"
INT_MAX = 2_147_483_647

# columns the crawler always fills
BASE_COLS = ["tweet_id", "post_url", "keyword", "content_type", "author_username", "author_name",
             "author_url", "text", "language", "hashtags", "mentions", "external_links",
             "attachments", "is_video", "like_count", "retweet_count", "reply_count",
             "impression_count", "bookmark_count", "is_reply", "parent_tweet_id", "posted_at",
             "scraped_at", "entities", "conversation_id", "raw_json"]
# columns filled only when the scraper provides them (NULL never overwrites existing data)
OPTIONAL_COLS = ["author_id", "author_profile_picture", "is_verified", "quote_count", "is_ad",
                 "referenced_tweet_id", "referenced_full_text", "referenced_author_id"]
COLS = BASE_COLS + OPTIONAL_COLS
JSON_COLS = {"hashtags", "mentions", "external_links", "attachments", "entities", "raw_json"}

_ID_RE = re.compile(r"/status/(\d+)")


def _cnt(v):
    return None if v is None else min(int(v), INT_MAX)


def _dumps(obj):
    return json.dumps(obj, ensure_ascii=False, default=str)


def to_row(t: dict) -> dict:
    """Map one normalized tweet dict onto the crawler-owned posts table."""
    sources = t.get("sources") or []
    reply_src = next((s for s in sources if s.get("type") == "reply"), None)
    kw_src = next((s for s in sources if s.get("type") == "keyword"), None)

    parent = t.get("in_reply_to_id")
    conv = t.get("conversation_id")
    if reply_src:  # DOM-only fallback when the API gave no reply metadata
        root = _ID_RE.search(reply_src.get("value") or "")
        root = root.group(1) if root else None
        parent = parent or root
        conv = conv or root
    is_reply = bool(parent) or bool(reply_src)

    if is_reply:
        ctype = CT_REPLY
    elif t.get("is_repost"):
        ctype = CT_REPOST
    else:
        ctype = CT_POST

    return {
        "tweet_id": t["id"],
        "post_url": t.get("url"),
        "keyword": kw_src.get("value") if kw_src else None,
        "content_type": ctype,
        "author_username": t.get("author_username"),
        "author_name": t.get("author_name"),
        "author_url": f"https://x.com/{t['author_username']}" if t.get("author_username") else None,
        "text": t.get("text"),
        "language": t.get("lang"),
        "hashtags": t.get("hashtags") or [],
        "mentions": t.get("mentions") or [],
        "external_links": t.get("urls") or [],
        "attachments": t.get("media") or [],
        "is_video": bool(t.get("has_video")),
        "like_count": _cnt(t.get("likes_count")),
        "retweet_count": _cnt(t.get("reposts_count")),
        "reply_count": _cnt(t.get("replies_count")),
        "impression_count": _cnt(t.get("views_count")),
        "bookmark_count": _cnt(t.get("bookmarks_count")),
        "is_reply": is_reply,
        "parent_tweet_id": parent,
        "posted_at": t.get("created_at"),
        "scraped_at": t.get("scraped_at"),
        "entities": {"hashtags": t.get("hashtags") or [], "mentions": t.get("mentions") or [],
                     "urls": t.get("urls") or [], "media_urls": t.get("media_urls") or []},
        "conversation_id": conv,
        "raw_json": t,
        # --- optional: stay NULL until the normalizer/scraper supplies them ---
        "author_id": t.get("author_id"),
        "author_profile_picture": t.get("author_profile_picture") or t.get("author_avatar"),
        "is_verified": t.get("is_verified"),
        "quote_count": _cnt(t.get("quotes_count")),
        "is_ad": t.get("is_ad"),
        "referenced_tweet_id": t.get("referenced_tweet_id") or t.get("quoted_tweet_id"),
        "referenced_full_text": t.get("referenced_full_text"),
        "referenced_author_id": t.get("referenced_author_id"),
    }


class Database:
    def __init__(self):
        self.conn = None
        self._connect()
        self.ensure_monitoring_schema()

    def ensure_monitoring_schema(self):
        """Create the crawler's two new tables; never modify legacy tables."""
        self._ensure_conn()
        sql = f"""
        CREATE TABLE IF NOT EXISTS {TABLE} (
            tweet_id TEXT PRIMARY KEY,
            post_url TEXT,
            keyword TEXT,
            content_type TEXT NOT NULL DEFAULT 'post',
            author_username TEXT,
            author_name TEXT,
            author_url TEXT,
            text TEXT,
            language TEXT,
            hashtags JSONB NOT NULL DEFAULT '[]'::jsonb,
            mentions JSONB NOT NULL DEFAULT '[]'::jsonb,
            external_links JSONB NOT NULL DEFAULT '[]'::jsonb,
            attachments JSONB NOT NULL DEFAULT '[]'::jsonb,
            is_video BOOLEAN NOT NULL DEFAULT FALSE,
            like_count BIGINT,
            retweet_count BIGINT,
            reply_count BIGINT,
            impression_count BIGINT,
            bookmark_count BIGINT,
            is_reply BOOLEAN NOT NULL DEFAULT FALSE,
            parent_tweet_id TEXT,
            posted_at TIMESTAMPTZ,
            scraped_at TIMESTAMPTZ,
            entities JSONB NOT NULL DEFAULT '{{}}'::jsonb,
            conversation_id TEXT,
            raw_json JSONB NOT NULL DEFAULT '{{}}'::jsonb,
            author_id TEXT,
            author_profile_picture TEXT,
            is_verified BOOLEAN,
            quote_count BIGINT,
            is_ad BOOLEAN,
            referenced_tweet_id TEXT,
            referenced_full_text TEXT,
            referenced_author_id TEXT,
            first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            last_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            is_deleted BOOLEAN NOT NULL DEFAULT FALSE,
            deletion_detected_at TIMESTAMPTZ,
            availability_status TEXT NOT NULL DEFAULT 'available',
            last_checked_at TIMESTAMPTZ,
            missing_since_at TIMESTAMPTZ,
            missing_observations INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX IF NOT EXISTS idx_x_crawler_posts_parent_reply
            ON {TABLE} (parent_tweet_id) WHERE is_reply = TRUE;
        CREATE INDEX IF NOT EXISTS idx_x_crawler_posts_availability
            ON {TABLE} (availability_status, is_deleted);
        CREATE INDEX IF NOT EXISTS idx_x_crawler_posts_author
            ON {TABLE} (lower(author_username));

        CREATE TABLE IF NOT EXISTS {PROFILE_TABLE} (
            username TEXT PRIMARY KEY,
            display_name TEXT,
            verified BOOLEAN,
            followers_count BIGINT,
            following_count BIGINT,
            bio TEXT,
            location TEXT,
            join_date TEXT,
            last_updated TIMESTAMPTZ NOT NULL DEFAULT now(),
            ingested_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            user_id TEXT,
            profile_image_url TEXT,
            status TEXT NOT NULL DEFAULT 'active',
            last_scraped_at TIMESTAMPTZ,
            posts_last_run INTEGER NOT NULL DEFAULT 0
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_x_crawler_profiles_username_lower
            ON {PROFILE_TABLE} (lower(username));
        """
        with self.conn.cursor() as cur:
            cur.execute(sql)
        self.conn.commit()

    # ------------------------------------------------------------ connection
    def _connect(self):
        self.conn = psycopg2.connect(
            host=os.environ["PG_HOST"],
            port=os.getenv("PG_PORT", "5432"),
            dbname=os.environ["PG_DBNAME"],
            user=os.environ["PG_USER"],
            password=os.environ["PG_PASSWORD"],
            connect_timeout=10,
            keepalives=1,
            keepalives_idle=30,
            keepalives_interval=10,
            keepalives_count=5,
        )

    def _ensure_conn(self):
        """Reconnect if the connection was dropped while the crawler was busy."""
        if self.conn is not None and not self.conn.closed:
            try:
                with self.conn.cursor() as cur:
                    cur.execute("SELECT 1")
                self.conn.rollback()
                return
            except psycopg2.Error:
                pass
        try:
            self.conn.close()
        except Exception:
            pass
        log.info("DB connection was lost, reconnecting")
        self._connect()

    # ------------------------------------------------------------ lookups
    def get_existing_ids(self) -> set:
        self._ensure_conn()
        with self.conn.cursor() as cur:
            cur.execute(f"SELECT tweet_id FROM {TABLE}")
            return {r[0] for r in cur.fetchall()}

    def get_existing_profiles(self) -> set:
        """Accounts whose profile info was already scraped (last_scraped_at is set)."""
        self._ensure_conn()
        with self.conn.cursor() as cur:
            cur.execute(f"SELECT lower(username) FROM {PROFILE_TABLE} "
                        f"WHERE last_scraped_at IS NOT NULL")
            return {r[0] for r in cur.fetchall()}

    # ------------------------------------------------------------ tweets
    _UPD = (f"UPDATE {TABLE} SET "
            + ",".join(f"{c}=%({c})s" for c in BASE_COLS if c != "tweet_id")
            + "," + ",".join(f"{c}=COALESCE(%({c})s,{c})" for c in OPTIONAL_COLS)
            + ", updated_at=now(), last_seen_at=now(), last_checked_at=now(), "
              "is_deleted=FALSE, deletion_detected_at=NULL, availability_status='available', "
              "missing_since_at=NULL, missing_observations=0 WHERE tweet_id=%(tweet_id)s")

    def _upsert_tweet(self, cur, t: dict) -> bool:
        """Update-then-insert by tweet_id. Returns True if a new row was inserted."""
        row = to_row(t)
        for c in JSON_COLS:
            row[c] = Json(row[c], dumps=_dumps)
        cur.execute(self._UPD, row)
        if cur.rowcount:
            return False
        # insert: skip optional columns that are NULL so DB defaults still apply
        cols = [c for c in COLS if c in BASE_COLS or row[c] is not None]
        cur.execute(f"INSERT INTO {TABLE} ({','.join(cols)}) "
                    f"VALUES ({','.join(f'%({c})s' for c in cols)})", row)
        return True

    def _save_batch(self, batch):
        new = upd = 0
        with self.conn.cursor() as cur:
            for t in batch:
                if self._upsert_tweet(cur, t):
                    new += 1
                else:
                    upd += 1
        self.conn.commit()
        return new, upd

    def _save_individually(self, batch):
        """Fallback after a data error: one row per transaction, bad rows are skipped."""
        new = upd = failed = 0
        for t in batch:
            try:
                with self.conn.cursor() as cur:
                    is_new = self._upsert_tweet(cur, t)
                self.conn.commit()
                new += is_new
                upd += not is_new
            except (psycopg2.OperationalError, psycopg2.InterfaceError):
                raise
            except psycopg2.Error as e:
                self.conn.rollback()
                failed += 1
                log.warning("Tweet %s not saved: %s", t.get("id"), str(e).strip().splitlines()[0])
        return new, upd, failed

    def save_tweets(self, tweets: list, batch_size: int = 50) -> dict:
        """Returns {'inserted': n, 'updated': n, 'failed': n}."""
        self._ensure_conn()
        total_new = total_upd = total_failed = 0
        for i in range(0, len(tweets), batch_size):
            batch = tweets[i:i + batch_size]
            no = i // batch_size + 1
            for attempt in (1, 2, 3):
                try:
                    n, u = self._save_batch(batch)
                    total_new += n
                    total_upd += u
                    break
                except (psycopg2.OperationalError, psycopg2.InterfaceError) as e:
                    log.warning("Batch %d: connection problem (attempt %d): %s", no, attempt,
                                str(e).strip().splitlines()[0])
                    if attempt == 3:
                        raise
                    self._ensure_conn()
                except psycopg2.Error as e:
                    log.warning("Batch %d: %s -> retrying row by row", no,
                                str(e).strip().splitlines()[0])
                    self.conn.rollback()
                    n, u, f = self._save_individually(batch)
                    total_new += n
                    total_upd += u
                    total_failed += f
                    break
        log.info("Saved to %s: %d new, %d updated, %d failed",
                 TABLE, total_new, total_upd, total_failed)
        return {"inserted": total_new, "updated": total_upd, "failed": total_failed}

    def get_replies_for_parent(self, parent_tweet_id: str) -> list:
        """Return stored replies associated with a configured conversation root."""
        self._ensure_conn()
        with self.conn.cursor() as cur:
            cur.execute(
                f"SELECT tweet_id, post_url FROM {TABLE} "
                "WHERE parent_tweet_id=%s AND is_reply=TRUE",
                (str(parent_tweet_id),))
            return [{"tweet_id": r[0], "post_url": r[1]} for r in cur.fetchall()]

    def mark_tweet_available(self, tweet_id: str):
        self._ensure_conn()
        with self.conn.cursor() as cur:
            cur.execute(
                f"UPDATE {TABLE} SET availability_status='available', is_deleted=FALSE, "
                "deletion_detected_at=NULL, last_seen_at=now(), last_checked_at=now(), "
                "missing_since_at=NULL, missing_observations=0, updated_at=now() "
                "WHERE tweet_id=%s", (str(tweet_id),))
        self.conn.commit()

    def mark_tweet_unavailable(self, tweet_id: str):
        """Record a failed/ambiguous check, never infer deletion from it."""
        self._ensure_conn()
        with self.conn.cursor() as cur:
            cur.execute(
                f"UPDATE {TABLE} SET availability_status='unavailable', last_checked_at=now(), "
                "missing_since_at=COALESCE(missing_since_at, now()), "
                "missing_observations=missing_observations+1, updated_at=now() "
                "WHERE tweet_id=%s AND is_deleted=FALSE", (str(tweet_id),))
        self.conn.commit()

    def mark_tweet_deleted(self, tweet_id: str):
        """Call only after the individual status page explicitly confirms deletion."""
        self._ensure_conn()
        with self.conn.cursor() as cur:
            cur.execute(
                f"UPDATE {TABLE} SET is_deleted=TRUE, availability_status='deleted', "
                "deletion_detected_at=COALESCE(deletion_detected_at, now()), "
                "last_checked_at=now(), missing_since_at=COALESCE(missing_since_at, now()), "
                "missing_observations=missing_observations+1, updated_at=now() "
                "WHERE tweet_id=%s", (str(tweet_id),))
        self.conn.commit()

    # ------------------------------------------------------------ profiles
    def save_profiles(self, profiles: list) -> int:
        """Update-then-insert by username. Existing values are never overwritten with NULL."""
        self._ensure_conn()
        T = PROFILE_TABLE
        light = (f"UPDATE {T} SET last_scraped_at=now(), posts_last_run=%(posts_last_run)s "
                 f"WHERE lower(username)=lower(%(username)s)")
        upd = (f"UPDATE {T} SET display_name=COALESCE(%(display_name)s, display_name), "
               f"verified=COALESCE(%(verified)s, verified), "
               f"followers_count=COALESCE(%(followers_count)s, followers_count), "
               f"following_count=COALESCE(%(following_count)s, following_count), "
               f"bio=COALESCE(%(bio)s, bio), location=COALESCE(%(location)s, location), "
               f"join_date=COALESCE(%(join_date)s, join_date), "
               f"user_id=COALESCE(%(user_id)s, user_id), "
               f"profile_image_url=COALESCE(%(profile_image_url)s, profile_image_url), "
               f"last_updated=now(), last_scraped_at=now(), posts_last_run=%(posts_last_run)s "
               f"WHERE lower(username)=lower(%(username)s)")
        ins = (f"INSERT INTO {T} (username, display_name, verified, followers_count, "
               f"following_count, bio, location, join_date, last_updated, ingested_at, user_id, "
               f"profile_image_url, status, last_scraped_at, posts_last_run) VALUES "
               f"(%(username)s, %(display_name)s, %(verified)s, %(followers_count)s, "
               f"%(following_count)s, %(bio)s, %(location)s, %(join_date)s, now(), now(), "
               f"%(user_id)s, %(profile_image_url)s, %(status)s, now(), %(posts_last_run)s)")
        keys = ("username", "display_name", "verified", "followers_count", "following_count",
                "bio", "location", "join_date", "user_id", "profile_image_url")
        n = 0
        for p in profiles:
            row = {k: p.get(k) for k in keys}
            row["posts_last_run"] = p.get("posts_last_run", 0)
            row["status"] = PROFILE_STATUS_NEW
            try:
                with self.conn.cursor() as cur:
                    cur.execute(light if p.get("known") else upd, row)
                    if cur.rowcount == 0 and not p.get("known"):
                        cur.execute(ins, row)
                self.conn.commit()
                n += 1
            except psycopg2.Error as e:
                try:
                    self.conn.rollback()
                except psycopg2.Error:
                    self._ensure_conn()
                log.warning("Profile @%s not saved: %s", p.get("username"),
                            str(e).strip().splitlines()[0])
        return n

    def close(self):
        try:
            self.conn.close()
        except Exception:
            pass