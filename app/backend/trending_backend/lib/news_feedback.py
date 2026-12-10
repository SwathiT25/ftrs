"""Reader feedback on the bell's stories: a thumbs up / thumbs down per story, and for a thumbs down the reasons (chips).

Only our own table `bell_feedback` in the derived schema is written; nothing else (no source table, no OpenSearch). One row per
(user, story, day): voting again replaces the row, taking the vote back deletes it. Each row carries a SNAPSHOT of the story as it was shown
(title, rank, phase, article / publisher counts, sources), because story ids change when chains are rebuilt and a vote must stay readable
afterwards. The feedback is only collected here - nothing in the ranking reads it (scripts/news_feedback_report.py summarises it).
"""
from __future__ import annotations

import datetime as dt
import re
import threading
import time
from collections import defaultdict, deque
from typing import Iterable, Optional

import psycopg2

from . import news_pgstore as PGS

REASONS = ("not_important", "not_trending", "wrong_country", "duplicate", "bad_summary", "other")
LABELS = {"not_important": "Not important", "not_trending": "Not trending", "wrong_country": "Wrong country",
          "duplicate": "Same as another story", "bad_summary": "Bad summary", "other": "Something else"}
USER_RE = re.compile(r"^[A-Za-z0-9_.:@-]{1,64}$")
STORY_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")
MAX_COMMENT = 300                         # characters of free text with a thumbs down
RATE_PER_MIN = 60                         # votes per user per minute (a click on a chip is a vote too)

DDL = """
CREATE TABLE IF NOT EXISTS bell_feedback (
  user_key text NOT NULL, story_id text NOT NULL, day date NOT NULL,
  vote smallint NOT NULL, reasons text,
  country text, tax text, keyword text, period text, rank integer,
  title text, phase text, n_articles integer, n_publishers integer, latest_activity timestamptz, summary_by text, sources text,
  snap text, created_at timestamptz, updated_at timestamptz, comment text,
  PRIMARY KEY (user_key, story_id, day));
ALTER TABLE bell_feedback ADD COLUMN IF NOT EXISTS comment text;
CREATE INDEX IF NOT EXISTS bell_feedback_day ON bell_feedback (day);
"""

_ENSURED: set = set()
_LOCK = threading.Lock()
_HITS: dict = defaultdict(deque)


class FeedbackError(ValueError):
    pass


def clean_reasons(reasons) -> list:
    if reasons in (None, ""):
        return []
    if not isinstance(reasons, (list, tuple)) or len(reasons) > len(REASONS):
        raise FeedbackError("bad reasons")
    out = []
    for r in reasons:
        if r not in REASONS:
            raise FeedbackError("unknown reason")
        if r not in out:
            out.append(r)
    return [r for r in REASONS if r in out]


_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def clean_comment(text) -> Optional[str]:
    """Free text of a thumbs down: plain text, line breaks become spaces, at most MAX_COMMENT characters (longer is refused, not cut)."""
    if text in (None, ""):
        return None
    if not isinstance(text, str):
        raise FeedbackError("bad comment")
    t = re.sub(r"\s+", " ", _CTRL.sub("", text)).strip()
    if len(t) > MAX_COMMENT:
        raise FeedbackError(f"comment is longer than {MAX_COMMENT} characters")
    return t or None


def check_rate(user: str, now: Optional[float] = None) -> bool:
    now = time.monotonic() if now is None else now
    with _LOCK:
        q = _HITS[user]
        while q and now - q[0] > 60:
            q.popleft()
        if not q:
            _HITS.pop(user, None)
            q = _HITS[user]
        if len(q) >= RATE_PER_MIN:
            return False
        q.append(now)
        if len(_HITS) > 5000:                 # never grow without bound
            _HITS.clear()
        return True


class FeedbackStore:
    """Short-lived connections (a vote is rare); the table is created on first use if the engine has not made it yet."""

    def __init__(self, schema: str):
        self.schema = schema

    def _connect(self):
        s = PGS.derived_settings()
        con = psycopg2.connect(host=s["host"], port=s["port"], user=s["user"], password=s["password"], dbname=s["dbname"], connect_timeout=15,
                               application_name="news_bell_feedback", options=f"-c search_path={self.schema} -c TimeZone=UTC -c statement_timeout=15000")
        con.autocommit = True
        self._ensure(con)
        return con

    def _ensure(self, con) -> None:
        key = (self.schema, PGS.derived_settings()["host"])
        if key in _ENSURED:
            return
        cur = con.cursor()
        for attempt in (0, 1):
            try:
                cur.execute(DDL)                 # idempotent: creates the table, or adds a column an older table lacks
                break
            except psycopg2.Error:             # two processes creating it at once: look again
                if attempt:
                    raise
        _ENSURED.add(key)

    def save(self, user: str, story_id: str, vote: int, reasons: Iterable[str], snap: dict, day: Optional[dt.date] = None, comment: Optional[str] = None) -> None:
        """vote 1 / -1 stores (or replaces) the row; 0 takes the vote back."""
        day = day or dt.datetime.now(dt.timezone.utc).date()
        con = self._connect()
        try:
            cur = con.cursor()
            if vote == 0:
                cur.execute("DELETE FROM bell_feedback WHERE user_key = %s AND story_id = %s AND day = %s", (user, story_id, day))
                return
            cur.execute(
                """INSERT INTO bell_feedback (user_key, story_id, day, vote, reasons, country, tax, keyword, period, rank, title, phase, n_articles,
                                              n_publishers, latest_activity, summary_by, sources, snap, comment, created_at, updated_at)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s, now(), now())
                   ON CONFLICT (user_key, story_id, day) DO UPDATE SET vote = EXCLUDED.vote, reasons = EXCLUDED.reasons, country = EXCLUDED.country,
                     tax = EXCLUDED.tax, keyword = EXCLUDED.keyword, period = EXCLUDED.period, rank = EXCLUDED.rank, title = EXCLUDED.title,
                     phase = EXCLUDED.phase, n_articles = EXCLUDED.n_articles, n_publishers = EXCLUDED.n_publishers,
                     latest_activity = EXCLUDED.latest_activity, summary_by = EXCLUDED.summary_by, sources = EXCLUDED.sources,
                     snap = EXCLUDED.snap, comment = EXCLUDED.comment, updated_at = now()""",
                (user, story_id, day, vote, "|".join(reasons) if vote < 0 and reasons else None, snap.get("country"), snap.get("tax"), snap.get("keyword"),
                 snap.get("period"), snap.get("rank"), snap.get("title"), snap.get("phase"), snap.get("n_articles"), snap.get("n_publishers"),
                 snap.get("latest_activity"), snap.get("summary_by"), snap.get("sources"), snap.get("snap", "server"), comment if vote < 0 else None))
        finally:
            con.close()

    def votes(self, user: str, story_ids: list, day: Optional[dt.date] = None) -> dict:
        """{story_id: {"vote": 1 | -1, "reasons": [...], "comment": "..."}} of this user for today (UTC) among the given stories."""
        if not story_ids:
            return {}
        day = day or dt.datetime.now(dt.timezone.utc).date()
        con = self._connect()
        try:
            cur = con.cursor()
            cur.execute("SELECT story_id, vote, reasons, comment FROM bell_feedback WHERE user_key = %s AND day = %s AND story_id = ANY(%s)", (user, day, list(story_ids)))
            return {r[0]: {"vote": int(r[1]), "reasons": [x for x in (r[2] or "").split("|") if x], "comment": r[3] or ""} for r in cur.fetchall()}
        finally:
            con.close()
