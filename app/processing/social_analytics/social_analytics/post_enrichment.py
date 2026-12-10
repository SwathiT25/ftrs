"""
Incremental Post Enrichment Stage (Direct PostgreSQL -> public.post_enrichment).

Reads newly scraped posts across all monitored platform tables in PostgreSQL,
computes:
  - Sentiment / tone score (optional XLM-RoBERTa if enabled & installed,
    otherwise deterministic multilingual/English lexicon + negation scorer)
  - Readability score & word count
  - Viewless engagement & age-conditional virality percentile (via stats_v2)

Upserts into ``public.post_enrichment`` using the canonical SHA-1 ``post_uid``
(``sha1(f"{platform}:{native_id}")``) expected by ``social_signal_service``.
"""
from __future__ import annotations

import hashlib
import logging
import math
import os
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import psycopg2.extras
from sqlalchemy import text

from social_analytics.db import engine
from social_analytics.stats_v2 import age_conditional_percentile

logger = logging.getLogger(__name__)

# Canonical mapping from PostgreSQL table -> (analytics platform key, id_col, text_cols, time_col, eng_cols)
PLATFORM_TABLE_SPECS: List[Dict[str, Any]] = [
    {"table": "twitter_posts", "platform": "twitter", "id": "tweet_id", "text": ["translated_text", "text"], "time": "posted_at", "eng": ["like_count", "retweet_count", "reply_count"]},
    {"table": "x_posts", "platform": "twitter", "id": "tweet_id", "text": ["translated_text", "text"], "time": "posted_at", "eng": ["like_count", "retweet_count", "reply_count"]},
    {"table": "youtube_videos", "platform": "youtube_video", "id": "video_id", "text": ["translated_video_title", "video_title", "translated_video_description", "video_description"], "time": "video_published_at", "eng": ["video_like_count", "video_comment_count"]},
    {"table": "telegram_posts", "platform": "telegram", "id": "id", "text": ["translated_text", "text"], "time": "posted_at", "eng": ["forwards", "views"]},
    {"table": "reddit_posts", "platform": "reddit", "id": "id", "text": ["translated_title", "title", "translated_body", "body"], "time": "posted_at", "eng": ["score", "comment_count"]},
    {"table": "instagram_posts", "platform": "instagram", "id": "id", "text": ["translated_caption", "caption"], "time": "posted_at", "eng": ["likes_count", "comment_count"]},
    {"table": "facebook_posts", "platform": "facebook", "id": "post_id", "text": ["translated_post_text", "post_text"], "time": "posted_time", "eng": ["reactions_count", "comments_count", "shares_count"]},
    {"table": "facebook_profile_posts", "platform": "facebook", "id": "post_id", "text": ["translated_message", "message"], "time": "posted_time", "eng": ["reactions_count", "comments_count"]},
    {"table": "tiktok_posts", "platform": "tiktok", "id": "post_id", "text": ["translated_desc", "desc"], "time": "create_time_local", "eng": ["digg_count", "comment_count", "share_count"]},
    {"table": "linkedin_posts", "platform": "linkedin", "id": "id", "text": ["translated_main_text", "main_text", "translated_title", "title"], "time": "posted_at", "eng": ["reaction_count", "comment_count"]},
    {"table": "snapchat_posts", "platform": "snapchat", "id": "id", "text": ["translated_caption", "caption", "translated_title", "title"], "time": "posted_at", "eng": ["likes", "comments"]},
    {"table": "mastodon_posts", "platform": "mastodon", "id": "id", "text": ["translated_content_text", "content_text"], "time": "created_at", "eng": ["favourites_count", "reblogs_count", "replies_count"]},
    {"table": "truthsocial_posts", "platform": "truthsocial", "id": "post_id", "text": ["translated_text_plain", "text_plain"], "time": "created_at", "eng": ["favourites_count", "reblogs_count", "replies_count"]},
    {"table": "pinterest_posts", "platform": "pinterest", "id": "id", "text": ["translated_description", "description", "translated_title", "title"], "time": "posted_at", "eng": ["comment_count"]},
    {"table": "whatsapp_posts", "platform": "whatsapp", "id": "id", "text": ["translated_text", "text", "translated_caption", "caption"], "time": "posted_at", "eng": []},
    {"table": "baidu_tieba_posts", "platform": "baidu_tieba", "id": "id", "text": ["translated_content", "content", "translated_title", "title"], "time": "posted_time", "eng": ["like_count", "reply_count"]},
    {"table": "baidu_video_posts", "platform": "baidu_video", "id": "id", "text": ["translated_title", "title"], "time": "posted_time", "eng": ["likes", "comment_count"]},
    {"table": "discord_posts", "platform": "discord", "id": "id", "text": ["translated_content", "content"], "time": "timestamp", "eng": []},
    {"table": "kashmirfight_posts", "platform": "kashmirfight", "id": "id", "text": ["translated_message_content", "message_content"], "time": "posted_at", "eng": []},
    {"table": "rocketchat_messages", "platform": "rocketchat", "id": "id", "text": ["translated_text", "text"], "time": "posted_at", "eng": []},
    {"table": "weibo_posts", "platform": "weibo", "id": "id", "text": ["translated_text", "text"], "time": "posted_at", "eng": ["attitudes_count", "comments_count", "reposts_count"]},
    {"table": "chirpwire_posts", "platform": "chirpwire", "id": "id", "text": ["translated_post_text", "post_text"], "time": "posted_at", "eng": ["likes_count", "comments_count", "reposts_count"]},
    {"table": "wechat_posts", "platform": "wechat", "id": "id", "text": ["translated_content_text", "content_text", "translated_title", "title"], "time": "published_at", "eng": []},
    {"table": "baidu_images", "platform": "baidu_images", "id": "id", "text": ["translated_source_page_title", "source_page_title"], "time": "collected_time", "eng": []},
]

_WORD_RE = re.compile(r"[A-Za-z0-9\u0900-\u097F\u0600-\u06FF\u4E00-\u9FFF]+")
_SENT_RE = re.compile(r"[.!?।\n]+")

_NEG_WORDS = frozenset({
    "attack", "attacks", "killed", "kill", "killing", "dead", "death", "deaths", "terror",
    "terrorist", "terrorism", "bomb", "blast", "explosion", "war", "conflict", "clash",
    "clashes", "strike", "strikes", "threat", "threats", "crisis", "violence", "violent",
    "hostile", "aggression", "invasion", "incursion", "ambush", "militant", "insurgent",
    "extremist", "casualties", "injured", "wounded", "destroy", "destroyed", "collapse",
    "sanction", "sanctions", "condemn", "condemned", "protest", "protests", "riot", "riots",
    "corrupt", "corruption", "scam", "fraud", "fake", "lies", "lie", "propaganda", "hate",
    "shame", "fail", "failed", "failure", "disaster", "tragedy", "danger", "dangerous",
    "illegal", "arrest", "arrested", "detained", "espionage", "cyberattack", "breach",
    "ransomware", "sabotage", "blockade", "tension", "tensions", "escalate", "escalation",
    "worst", "terrible", "horrible", "bad", "wrong", "angry", "outrage", "fear", "panic",
})

_POS_WORDS = frozenset({
    "peace", "peaceful", "success", "successful", "growth", "win", "won", "victory",
    "progress", "safe", "safety", "secure", "security", "prosper", "prosperity", "cooperate",
    "cooperation", "alliance", "agreement", "treaty", "accord", "diplomacy", "diplomatic",
    "stability", "stable", "support", "supported", "aid", "relief", "rescue", "rescued",
    "hero", "brave", "proud", "pride", "honor", "honour", "celebrate", "celebration",
    "development", "innovation", "breakthrough", "milestone", "achieve", "achievement",
    "strengthen", "strong", "stronger", "boost", "improve", "improved", "improvement",
    "good", "great", "excellent", "amazing", "best", "positive", "welcome", "thank", "thanks",
    "congratulations", "hope", "hopeful", "unity", "united", "partnership", "friendly",
})

_NEGATORS = frozenset({"not", "no", "never", "neither", "nor", "without", "dont", "don't", "cannot", "can't"})


def sha1_uid(platform: str, native_id: Any) -> str:
    return hashlib.sha1(f"{platform}:{native_id}".encode("utf-8", errors="ignore")).hexdigest()


def _score_text_tone_lexicon(text_val: Optional[str]) -> Tuple[float, str]:
    """Return continuous deterministic lexicon tone score in [-1.0, +1.0] and model tag."""
    if not text_val or not text_val.strip():
        return 0.0, "lexicon_v2"
    tokens = [t.lower() for t in _WORD_RE.findall(text_val)]
    if not tokens:
        return 0.0, "lexicon_v2"

    pos = 0.0
    neg = 0.0
    for i, tok in enumerate(tokens):
        negated = i > 0 and tokens[i - 1] in _NEGATORS
        if tok in _POS_WORDS:
            if negated:
                neg += 0.8
            else:
                pos += 1.0
        elif tok in _NEG_WORDS:
            if negated:
                pos += 0.6
            else:
                neg += 1.0

    total = pos + neg
    if total == 0:
        return 0.0, "lexicon_v2"
    raw = (pos - neg) / (total + 1.5)
    return round(max(-1.0, min(1.0, raw)), 4), "lexicon_v2"


def score_text_tone(text_val: Optional[str]) -> Tuple[float, str]:
    """Score via hosted cardiffnlp/twitter-xlm-roberta-base-sentiment if SENTIMENT_SERVICE_URL is set,
    falling back to deterministic ``lexicon_v2`` if unset or unreachable."""
    import os
    svc_url = os.getenv("SENTIMENT_SERVICE_URL", "").strip().rstrip("/")
    if not svc_url or not text_val or not text_val.strip():
        return _score_text_tone_lexicon(text_val)
    try:
        import requests
        r = requests.post(
            f"{svc_url}/v1/sentiment",
            json={"text": text_val[:1000]},
            timeout=float(os.getenv("SENTIMENT_TIMEOUT_S", "10")),
        )
        r.raise_for_status()
        res = (r.json().get("results") or [None])[0]
        if res and "tone_score" in res:
            return round(float(res["tone_score"]), 4), "xlm_roberta"
    except Exception:
        pass
    return _score_text_tone_lexicon(text_val)


def compute_readability_and_words(text_val: Optional[str]) -> Tuple[Optional[float], int]:
    """Compute approximate Flesch-Kincaid grade level and word count."""
    if not text_val:
        return None, 0
    words = _WORD_RE.findall(text_val)
    n_words = len(words)
    if n_words == 0:
        return None, 0
    if n_words < 5:
        return 6.0, n_words
    sents = [s for s in _SENT_RE.split(text_val) if s.strip()]
    n_sents = max(1, len(sents))
    avg_wps = n_words / n_sents
    avg_cpw = sum(len(w) for w in words) / n_words
    # Approximate syllables from character length (~3 chars/syllable)
    approx_spw = max(1.0, avg_cpw / 3.0)
    grade = 0.39 * avg_wps + 11.8 * approx_spw - 15.59
    return round(max(0.0, min(20.0, grade)), 2), n_words


def _get_schema_columns(conn) -> Dict[str, set]:
    rows = conn.execute(
        text("SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = 'public'")
    ).fetchall()
    out: Dict[str, set] = {}
    for t, c in rows:
        out.setdefault(t, set()).add(c)
    return out


def _recompute_recent_virality(conn, lookback_days: int = 90) -> int:
    """Recompute age-conditional virality percentiles for recent posts in post_enrichment."""
    rows = conn.execute(
        text(
            """
            SELECT post_uid, platform, posted_at, viewless_engagement
            FROM public.post_enrichment
            WHERE posted_at IS NOT NULL
              AND posted_at >= NOW() - (:days || ' days')::interval
              AND has_engagement = TRUE
            """
        ),
        {"days": lookback_days},
    ).fetchall()
    if not rows:
        return 0

    now_ts = datetime.now(timezone.utc)
    by_plat: Dict[str, List[Tuple[str, float, float]]] = {}
    for uid, plat, pat, eng in rows:
        if pat.tzinfo is None:
            pat = pat.replace(tzinfo=timezone.utc)
        age_hours = max(0.5, (now_ts - pat).total_seconds() / 3600.0)
        by_plat.setdefault(plat, []).append((uid, float(eng or 0), age_hours))

    updates: List[Tuple[float, bool, str]] = []
    for plat, items in by_plat.items():
        if len(items) < 10:
            for uid, eng, _ in items:
                pct = 0.90 if eng >= 100 else 0.40
                updates.append((pct, pct >= 0.90, uid))
            continue
        vals = np.array([math.log1p(max(0.0, x[1])) for x in items], dtype=float)
        ages = np.array([x[2] for x in items], dtype=float)
        groups = [plat] * len(items)
        pcts, _ = age_conditional_percentile(
            vals, ages, groups,
            bands=[6.0, 24.0, 72.0, 168.0, 720.0, 2160.0],
            min_band_n=15,
        )
        for (uid, eng, _), p in zip(items, pcts):
            if np.isnan(p):
                p = 0.50
            p_val = round(float(p), 4)
            is_v = bool(p_val >= 0.90 and eng >= 20)
            updates.append((p_val, is_v, uid))

    if updates:
        raw_conn = conn.connection
        with raw_conn.cursor() as cur:
            psycopg2.extras.execute_values(
                cur,
                """
                UPDATE public.post_enrichment AS pe
                SET virality_percentile = v.vp,
                    is_viral = v.iv
                FROM (VALUES %s) AS v(vp, iv, uid)
                WHERE pe.post_uid = v.uid
                """,
                updates,
                page_size=2000,
            )
    return len(updates)


def run_post_enrichment(
    limit_per_platform: Optional[int] = None,
    recompute_virality_days: int = 90,
) -> Dict[str, Any]:
    """Incrementally enrich newly scraped posts into public.post_enrichment."""
    t0 = time.time()
    total_inserted = 0
    per_platform: Dict[str, int] = {}

    # V.2 (09/12): bounded, newest-first runs, one short transaction per platform. On a fresh database the unbounded run held one
    # transaction over every post of every platform (a sentiment call per post) and was killed by idle_in_transaction_session_timeout.
    # Unset = the original behaviour (all pending posts, any order).
    if limit_per_platform is None:
        limit_per_platform = int(os.getenv("SOCIAL_ANALYTICS_POST_LIMIT", "0") or 0) or None
    since_days = int(os.getenv("SOCIAL_ANALYTICS_SINCE_DAYS", "0") or 0)
    with engine.begin() as conn:
        schema_cols = _get_schema_columns(conn)
    now_utc = datetime.now(timezone.utc)

    for spec in PLATFORM_TABLE_SPECS:
        with engine.begin() as conn:
            table = spec["table"]
            plat = spec["platform"]
            cols = schema_cols.get(table)
            if not cols or spec["id"] not in cols:
                continue

            id_col = spec["id"]
            time_col = spec["time"] if spec["time"] in cols else None
            avail_text = [c for c in spec["text"] if c in cols]
            if not avail_text:
                continue

            text_expr = (
                "COALESCE(" + ", ".join(f'NULLIF(CAST(t."{c}" AS text), \'\')' for c in avail_text) + ", '')"
            )
            time_expr = f'CAST(t."{time_col}" AS timestamptz)' if time_col else "NULL::timestamptz"
            topic_expr = 'CAST(t."topic" AS text)' if "topic" in cols else "NULL::text"
            subtopic_expr = 'CAST(t."subtopic" AS text)' if "subtopic" in cols else "NULL::text"

            avail_eng = [c for c in spec["eng"] if c in cols]
            if avail_eng:
                eng_expr = " + ".join(f'COALESCE(CAST(t."{c}" AS bigint), 0)' for c in avail_eng)
            else:
                eng_expr = "0::bigint"

            lim_sql = f"LIMIT {int(limit_per_platform)}" if limit_per_platform else ""
            since_sql = f"AND {time_expr} >= NOW() - INTERVAL '{since_days} days'" if (since_days and time_col) else ""
            order_sql = f"ORDER BY {time_expr} DESC NULLS LAST" if (time_col and limit_per_platform) else ""

            # Fetch only posts not yet in post_enrichment
            sql = f"""
                SELECT
                    CAST(t."{id_col}" AS text) AS native_id,
                    {time_expr} AS posted_at,
                    {text_expr} AS body_text,
                    {topic_expr} AS topic,
                    {subtopic_expr} AS subtopic,
                    ({eng_expr}) AS eng
                FROM public."{table}" t
                LEFT JOIN public.post_enrichment pe
                    ON pe.platform = :plat AND pe.native_id = CAST(t."{id_col}" AS text)
                WHERE pe.post_uid IS NULL
                  AND t."{id_col}" IS NOT NULL
                  {since_sql}
                {order_sql}
                {lim_sql}
            """
            rows = conn.execute(text(sql), {"plat": plat}).fetchall()
            if not rows:
                continue

            dedup: Dict[str, tuple] = {}
            for native_id, posted_at, body_text, topic, subtopic, eng in rows:
                uid = sha1_uid(plat, native_id)
                tone, model_tag = score_text_tone(body_text)
                readability, n_words = compute_readability_and_words(body_text)
                eng_val = int(eng or 0)
                has_eng = bool(avail_eng and eng_val > 0)
                is_viral = bool(eng_val >= 500)
                vp = 0.90 if is_viral else 0.40
                row_t = (
                    uid, plat, str(native_id), posted_at,
                    tone, True, model_tag,
                    0.0, True, "none",
                    readability, n_words,
                    topic, subtopic,
                    vp, is_viral, eng_val, has_eng, now_utc,
                )
                prev = dedup.get(uid)
                if prev is None or eng_val > prev[16]:
                    dedup[uid] = row_t
            batch: List[tuple] = list(dedup.values())

            raw_conn = conn.connection
            with raw_conn.cursor() as cur:
                psycopg2.extras.execute_values(
                    cur,
                    """
                    INSERT INTO public.post_enrichment (
                        post_uid, platform, native_id, posted_at,
                        tone_score, tone_valid, tone_model,
                        hate_score, hate_valid, hate_model,
                        readability_score, word_count,
                        topic, subtopic,
                        virality_percentile, is_viral, viewless_engagement, has_engagement, enriched_at
                    ) VALUES %s
                    ON CONFLICT (post_uid) DO UPDATE SET
                        topic = COALESCE(EXCLUDED.topic, public.post_enrichment.topic),
                        subtopic = COALESCE(EXCLUDED.subtopic, public.post_enrichment.subtopic),
                        viewless_engagement = GREATEST(public.post_enrichment.viewless_engagement, EXCLUDED.viewless_engagement),
                        has_engagement = (public.post_enrichment.has_engagement OR EXCLUDED.has_engagement),
                        enriched_at = EXCLUDED.enriched_at
                    """,
                    batch,
                    page_size=2000,
                )
            total_inserted += len(batch)
            per_platform[table] = len(batch)

    with engine.begin() as conn:
        virality_updated = _recompute_recent_virality(conn, lookback_days=recompute_virality_days)

    elapsed = round(time.time() - t0, 2)
    logger.info(
        "post_enrichment completed: %d new posts, %d virality percentiles updated in %.2fs",
        total_inserted, virality_updated, elapsed,
    )
    return {
        "rows_affected": total_inserted,
        "virality_updated": virality_updated,
        "per_platform": per_platform,
        "duration_sec": elapsed,
    }
