"""Report Generator alerts as notifications: the runs of the caller's News and Social alert sessions, with seen tracking.

* News runs live in the news database (``alert_session_runs`` / ``alert_sessions``, owner ``alert_sessions.created_by``).
* Social runs live in the social database (``sm_alert_session_runs`` / ``sm_alert_sessions``, owner ``user_id``), reached
  with the ``DB_*`` settings; if it cannot be reached the News alerts are still served (best effort, logged).
* Which runs an account has seen is kept in the news database (``report_alert_reads``), keyed (user, source, run).

Only runs that produced content count as notifications (status ``sent`` or ``partial``). Read-only on the alert-session
tables; the only writes are the read marks.
"""

from __future__ import annotations

import logging
import os
import re
import threading
from contextlib import contextmanager
from pathlib import Path

import psycopg2
import psycopg2.extras
import psycopg2.pool

from app.config import NEWS_PG

logger = logging.getLogger("backend.report_alerts")

_SCHEMA_PATH = Path(__file__).resolve().parent / "migrations" / "report_alert_reads.sql"
SOURCES = ("news", "social")
CONTENT_STATUSES = ("sent", "partial")
EXCERPT_CHARS = 240
MAX_FEED = 300
MAX_DAYS = 120

_pool: psycopg2.pool.ThreadedConnectionPool | None = None
_pool_lock = threading.Lock()      # guards creating the pool
_lock = threading.Lock()           # guards the one-time schema setup (which itself needs the pool: two locks, never the same one)
_schema_done = False


def day_tz() -> str:
    """The zone report-alert days are grouped in: the same S2 day zone as the map and the instability alerts."""
    return (os.environ.get("S2_DAY_TZ") or "Asia/Kolkata").strip() or "Asia/Kolkata"


def _news_pool():
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = psycopg2.pool.ThreadedConnectionPool(1, 3, **NEWS_PG.as_dsn_kwargs())
    return _pool


@contextmanager
def news_conn():
    ensure_schema()
    pool = _news_pool()
    conn = pool.getconn()
    try:
        with conn.cursor() as cur:
            cur.execute("SET TIME ZONE 'UTC'")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        pool.putconn(conn)


def social_connect():
    """A connection to the social database, or None when it is not configured / not reachable."""
    env = os.environ
    if not all(env.get(k) for k in ("DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD")):
        return None
    try:
        return psycopg2.connect(host=env["DB_HOST"], port=env["DB_PORT"], dbname=env["DB_NAME"], user=env["DB_USER"],
                                password=env["DB_PASSWORD"], connect_timeout=4)
    except Exception as exc:  # noqa: BLE001 -- the social side is optional
        logger.warning("report alerts: social database not reachable (%s)", exc.__class__.__name__)
        return None


# --- the two run queries (one per database) -------------------------------------------------------

_NEWS_SQL = ("SELECT r.id AS run_id, r.session_id, s.name, r.run_at, r.window_start, r.window_end, r.status, "
             "       r.article_count AS n_items, r.summary, (r.run_at AT TIME ZONE %(tz)s)::date AS day "
             "  FROM alert_session_runs r JOIN alert_sessions s ON s.id = r.session_id "
             " WHERE s.created_by = %(uid)s AND r.status = ANY(%(statuses)s){extra} ORDER BY r.run_at DESC, r.id DESC LIMIT %(limit)s")
_SOCIAL_SQL = ("SELECT r.id AS run_id, r.session_id, s.name, r.run_at, r.window_start, r.window_end, r.status, "
               "       r.post_count AS n_items, r.summary, (r.run_at AT TIME ZONE %(tz)s)::date AS day "
               "  FROM sm_alert_session_runs r JOIN sm_alert_sessions s ON s.id = r.session_id "
               " WHERE s.user_id = %(uid)s AND r.status = ANY(%(statuses)s){extra} ORDER BY r.run_at DESC, r.id DESC LIMIT %(limit)s")


def _since(days: int) -> str:
    return f" AND (r.run_at AT TIME ZONE %(tz)s)::date > ((now() AT TIME ZONE %(tz)s)::date - {int(days)})"


def _day(day: str | None) -> str:
    return " AND (r.run_at AT TIME ZONE %(tz)s)::date = %(day)s::date" if day else ""


def _run_rows(source: str, uid: int, *, day: str | None = None, days: int = 30, limit: int = MAX_FEED) -> list[dict]:
    extra = _day(day) if day else _since(days)
    params = {"tz": day_tz(), "uid": uid, "statuses": list(CONTENT_STATUSES), "limit": limit, "day": day}
    if source == "news":
        with news_conn() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(_NEWS_SQL.format(extra=extra), params)
            rows = [dict(r) for r in cur.fetchall()]
    else:
        conn = social_connect()
        if conn is None:
            return []
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(_SOCIAL_SQL.format(extra=extra), params)
                rows = [dict(r) for r in cur.fetchall()]
        except Exception as exc:  # noqa: BLE001
            logger.warning("report alerts: social runs unreadable (%s)", exc.__class__.__name__)
            return []
        finally:
            conn.close()
    for r in rows:
        r["source"] = source
    return rows


def _seen_ids(uid: int, rows: list[dict]) -> set[tuple[str, str]]:
    """{(source, run id as text)} of the given runs the account has seen."""
    if not rows:
        return set()
    out: set[tuple[str, str]] = set()
    with news_conn() as conn, conn.cursor() as cur:
        for source in SOURCES:
            ids = [str(r["run_id"]) for r in rows if r["source"] == source]
            if ids:
                cur.execute("SELECT run_id FROM report_alert_reads WHERE user_id = %s AND source = %s AND run_id = ANY(%s)", (uid, source, ids))
                out |= {(source, rid) for (rid,) in cur.fetchall()}
    return out


def excerpt(text: str | None) -> str:
    t = " ".join(str(text or "").replace("#", " ").replace("*", " ").split())
    return t if len(t) <= EXCERPT_CHARS else t[:EXCERPT_CHARS].rsplit(" ", 1)[0] + "…"


def item_of(r: dict, seen: bool) -> dict:
    return {"key": f"{r['source']}:{r['run_id']}", "source": r["source"], "run_id": str(r["run_id"]), "session_id": str(r["session_id"]),
            "name": r["name"] or "Alert session", "run_at": r["run_at"], "window_start": r["window_start"], "window_end": r["window_end"],
            "status": r["status"], "count": int(r["n_items"] or 0), "excerpt": excerpt(r.get("summary")),
            "day": r["day"].isoformat() if r.get("day") else None, "seen": seen}


# --- public operations -------------------------------------------------------------------------------

def feed(uid: int, *, status: str = "all", day: str | None = None, limit: int = 100) -> list[dict]:
    """The caller's report alerts, newest first, each with ``seen``. ``day`` (YYYY-MM-DD in the S2 day zone) restricts to one
    day; otherwise the last 30 days."""
    limit = max(1, min(MAX_FEED, int(limit)))
    rows = [r for s in SOURCES for r in _run_rows(s, uid, day=day, limit=limit)]
    seen = _seen_ids(uid, rows)
    items = [item_of(r, (r["source"], str(r["run_id"])) in seen) for r in rows]
    if status == "unseen":
        items = [i for i in items if not i["seen"]]
    elif status == "seen":
        items = [i for i in items if i["seen"]]
    items.sort(key=lambda i: (i["run_at"], i["run_id"]), reverse=True)
    return items[:limit]


def days(uid: int, n: int = 30) -> list[dict]:
    """Per day (S2 day zone): how many report alerts and how many are unseen. Newest day first."""
    n = max(1, min(MAX_DAYS, int(n)))
    rows = [r for s in SOURCES for r in _run_rows(s, uid, days=n, limit=5000)]
    seen = _seen_ids(uid, rows)
    out: dict[str, dict] = {}
    for r in rows:
        d = out.setdefault(r["day"].isoformat(), {"day": r["day"].isoformat(), "total": 0, "unseen": 0})
        d["total"] += 1
        if (r["source"], str(r["run_id"])) not in seen:
            d["unseen"] += 1
    return sorted(out.values(), key=lambda d: d["day"], reverse=True)


def unread(uid: int) -> dict:
    """{count: unseen in the last 30 days, today: unseen today}."""
    per_day = days(uid, 30)
    today_iso = _today()
    return {"count": sum(d["unseen"] for d in per_day), "today": sum(d["unseen"] for d in per_day if d["day"] == today_iso)}


def _today() -> str:
    with news_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT (now() AT TIME ZONE %s)::date", (day_tz(),))
        return cur.fetchone()[0].isoformat()


ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def parse_key(key: str) -> tuple[str, str] | None:
    """'news:12' / 'social:75146a17...' -> (source, run id as text); None for anything else."""
    src, _, rid = str(key).partition(":")
    return (src, rid) if src in SOURCES and ID_RE.match(rid) else None


def mark_seen(uid: int, keys: list[str] | None = None, *, all_: bool = False, day: str | None = None) -> int:
    """Mark the caller's OWN report alerts seen: the given keys, or all of them (optionally only those of one day).
    Keys that are not the caller's, unknown, or not content runs are ignored. -> how many were newly marked."""
    if all_:
        rows = [r for s in SOURCES for r in _run_rows(s, uid, day=day, days=MAX_DAYS, limit=5000)]
        pairs = {(r["source"], str(r["run_id"])) for r in rows}
    else:
        wanted = {p for p in (parse_key(k) for k in keys or []) if p}
        rows = [r for s in SOURCES for r in _run_rows(s, uid, days=MAX_DAYS, limit=5000)]
        pairs = {(r["source"], str(r["run_id"])) for r in rows} & wanted    # ownership: only runs of the caller's own sessions
    if not pairs:
        return 0
    with news_conn() as conn, conn.cursor() as cur:
        marked = 0
        for source, rid in sorted(pairs):
            cur.execute("INSERT INTO report_alert_reads (user_id, source, run_id) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING", (uid, source, rid))
            marked += cur.rowcount
        return marked


def detail(uid: int, source: str, run_id: str) -> dict | None:
    """One run in full: the whole summary, the references (articles / posts) it was written from, and what it was set up to
    watch. None when the run does not exist or is not the caller's."""
    if source not in SOURCES:
        return None
    if source == "news":
        with news_conn() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SELECT r.id AS run_id, r.session_id, s.name, r.run_at, r.window_start, r.window_end, r.status, r.article_count AS n_items, "
                        "r.summary, r.config_snapshot FROM alert_session_runs r JOIN alert_sessions s ON s.id = r.session_id "
                        "WHERE r.id = %s AND s.created_by = %s", (int(run_id) if str(run_id).isdigit() else -1, uid))
            row = cur.fetchone()
            if row is None:
                return None
            cur.execute("SELECT DISTINCT ON (ordinal) ordinal, headline, source, article_url AS url, published_at, matched_topic_code AS topic "
                        "FROM alert_session_run_articles WHERE run_id = %s ORDER BY ordinal, id", (int(run_id),))
            refs = [dict(r) for r in cur.fetchall()]
    else:
        conn = social_connect()
        if conn is None:
            return None
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute("SELECT r.id AS run_id, r.session_id, s.name, r.run_at, r.window_start, r.window_end, r.status, r.post_count AS n_items, "
                            "r.summary, r.config_snapshot FROM sm_alert_session_runs r JOIN sm_alert_sessions s ON s.id = r.session_id "
                            "WHERE r.id = %s AND s.user_id = %s", (run_id, uid))
                row = cur.fetchone()
                if row is None:
                    return None
                cur.execute("SELECT platform, author, content, date, url FROM sm_alert_session_run_posts WHERE run_id = %s ORDER BY id", (run_id,))
                refs = [{"ordinal": i, "headline": " ".join(str(p["content"] or "").split())[:160], "source": " · ".join(x for x in (p["platform"], p["author"]) if x),
                         "url": p["url"], "published_at": p["date"], "topic": None} for i, p in enumerate(cur.fetchall(), 1)]
        finally:
            conn.close()
    row = dict(row)
    row["source"] = source
    snap = row.pop("config_snapshot") or {}
    item = item_of({**row, "day": None}, True)
    item.update(summary=row.get("summary") or "", references=refs,
                config={k: snap.get(k) for k in ("keywords", "keyword", "mode", "topic_keywords", "domain_codes", "category_codes", "topic_codes",
                                                 "handles", "channels", "timezone") if snap.get(k) not in (None, "", [], {})})
    return item


# --- schema ---------------------------------------------------------------------------------------------

def ensure_schema() -> None:
    """Create the read-mark table once per process, and seed it once: every alert that existed before this feature counts as
    seen (no flood of 'unseen' on upgrade). Best effort for the social side (seeded separately when it is reachable)."""
    global _schema_done
    if _schema_done:
        return
    with _lock:
        if _schema_done:
            return
        pool = _news_pool()
        conn = pool.getconn()
        try:
            with conn.cursor() as cur:
                cur.execute(_SCHEMA_PATH.read_text(encoding="utf-8"))
                cur.execute("SELECT 1 FROM report_alert_meta WHERE k = 'seeded_news'")
                need_news = cur.fetchone() is None
                if need_news:
                    # A fresh database has no alert-session tables until the Summarizer first creates them: nothing to seed then.
                    cur.execute("SELECT to_regclass('alert_session_runs') IS NOT NULL AND to_regclass('alert_sessions') IS NOT NULL")
                    need_news = bool(cur.fetchone()[0])
                if need_news:
                    cur.execute("INSERT INTO report_alert_reads (user_id, source, run_id) SELECT s.created_by, 'news', r.id::text FROM alert_session_runs r "
                                "JOIN alert_sessions s ON s.id = r.session_id WHERE s.created_by IS NOT NULL AND r.status = ANY(%s) ON CONFLICT DO NOTHING",
                                (list(CONTENT_STATUSES),))
                    cur.execute("INSERT INTO report_alert_meta (k, v) VALUES ('seeded_news', 'yes') ON CONFLICT DO NOTHING")
                cur.execute("SELECT 1 FROM report_alert_meta WHERE k = 'seeded_social'")
                need_social = cur.fetchone() is None
            conn.commit()
            if need_social:
                soc = social_connect()
                if soc is not None:
                    try:
                        with soc.cursor() as scur:
                            scur.execute("SELECT s.user_id, r.id FROM sm_alert_session_runs r JOIN sm_alert_sessions s ON s.id = r.session_id "
                                         "WHERE s.user_id IS NOT NULL AND r.status = ANY(%s)", (list(CONTENT_STATUSES),))
                            pairs = scur.fetchall()
                        with conn.cursor() as cur:
                            psycopg2.extras.execute_values(cur, "INSERT INTO report_alert_reads (user_id, source, run_id) VALUES %s ON CONFLICT DO NOTHING",
                                                           [(u, "social", str(r)) for u, r in pairs])
                            cur.execute("INSERT INTO report_alert_meta (k, v) VALUES ('seeded_social', 'yes') ON CONFLICT DO NOTHING")
                        conn.commit()
                    finally:
                        soc.close()
            _schema_done = True
        except Exception:
            conn.rollback()
            logger.exception("report alert schema setup failed")
            raise
        finally:
            pool.putconn(conn)
