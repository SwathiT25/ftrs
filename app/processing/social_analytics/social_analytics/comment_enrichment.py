"""
Incremental Comment Enrichment & Daily Audience Sentiment Rollup Stage.

Populates:
  - ``public.comment_enrichment`` (from newly scraped ``youtube_comments``)
  - ``public.audience_metrics_daily`` (daily author vs. audience sentiment & gap)
"""
from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import psycopg2.extras
from sqlalchemy import text

from social_analytics.db import engine
from social_analytics.post_enrichment import sha1_uid, score_text_tone

logger = logging.getLogger(__name__)


def _tone_to_label(tone: float) -> str:
    if tone >= 0.15:
        return "positive"
    if tone <= -0.15:
        return "negative"
    return "neutral"


def run_comment_enrichment(limit: Optional[int] = None) -> Dict[str, Any]:
    """Incrementally score new YouTube comments and refresh audience_metrics_daily."""
    t0 = time.time()
    scored_comments = 0
    # V.2 (09/12): the upstream code read, scored (one sentiment-service call per comment, ~42 ms) and wrote all unscored
    # comments inside ONE transaction; with 60k comments that stayed open ~20 min and the server's 5-minute
    # idle-in-transaction limit killed it. Now: read (short), score with no transaction open, write (short), newest first,
    # at most SOCIAL_ANALYTICS_COMMENT_LIMIT per run (default: all, as upstream).
    if limit is None:
        limit = int(os.getenv("SOCIAL_ANALYTICS_COMMENT_LIMIT", "0") or 0) or None

    with engine.connect() as conn:
        lim_sql = f"LIMIT {int(limit)}" if limit else ""
        rows = conn.execute(
            text(
                f"""
                SELECT
                    yc.comment_id,
                    yc.video_id,
                    COALESCE(yc.is_reply, FALSE),
                    COALESCE(NULLIF(yc.translated_comment_text, ''), yc.comment_text, '')
                FROM public.youtube_comments yc
                LEFT JOIN public.comment_enrichment ce
                    ON ce.platform = 'youtube_video' AND ce.native_comment_id = CAST(yc.comment_id AS text)
                WHERE ce.comment_uid IS NULL
                  AND yc.comment_id IS NOT NULL
                ORDER BY yc.published_at DESC NULLS LAST
                {lim_sql}
                """
            )
        ).fetchall()

    batch: List[tuple] = []
    if rows:
        now_utc = datetime.now(timezone.utc)
        for cid, vid, is_reply, body in rows:
            c_uid = sha1_uid("youtube_comment", cid)
            p_uid = sha1_uid("youtube_video", vid or "")
            tone, _ = score_text_tone(body)
            label = _tone_to_label(tone)
            conf = round(min(0.95, 0.55 + abs(tone) * 0.4), 3)
            batch.append((c_uid, p_uid, "youtube_video", str(cid), bool(is_reply), tone, label, conf, now_utc))

    with engine.begin() as conn:
        if batch:
            raw_conn = conn.connection
            with raw_conn.cursor() as cur:
                psycopg2.extras.execute_values(
                    cur,
                    """
                    INSERT INTO public.comment_enrichment (
                        comment_uid, post_uid, platform, native_comment_id,
                        is_reply, tone_score, sentiment_label, label_confidence, scored_at
                    ) VALUES %s
                    ON CONFLICT (comment_uid) DO NOTHING
                    """,
                    batch,
                    page_size=2000,
                )
            scored_comments = len(batch)

        # Rollup daily author ('post') sentiment for audience-tracked platforms
        post_rollup = conn.execute(
            text(
                """
                INSERT INTO public.audience_metrics_daily (
                    day, platform, layer, n_posts, n_scored,
                    pos_pct, neu_pct, neg_pct, net_sentiment, mean_tone, gap_mean, updated_at
                )
                SELECT
                    CAST(posted_at AS DATE) AS day,
                    platform,
                    'post' AS layer,
                    COUNT(*) AS n_posts,
                    COUNT(*) FILTER (WHERE tone_valid) AS n_scored,
                    ROUND((100.0 * COUNT(*) FILTER (WHERE tone_score >= 0.15) / GREATEST(1, COUNT(*)))::numeric, 2) AS pos_pct,
                    ROUND((100.0 * COUNT(*) FILTER (WHERE tone_score > -0.15 AND tone_score < 0.15) / GREATEST(1, COUNT(*)))::numeric, 2) AS neu_pct,
                    ROUND((100.0 * COUNT(*) FILTER (WHERE tone_score <= -0.15) / GREATEST(1, COUNT(*)))::numeric, 2) AS neg_pct,
                    ROUND((100.0 * (COUNT(*) FILTER (WHERE tone_score >= 0.15) - COUNT(*) FILTER (WHERE tone_score <= -0.15)) / GREATEST(1, COUNT(*)))::numeric, 2) AS net_sentiment,
                    ROUND(AVG(COALESCE(tone_score, 0))::numeric, 4) AS mean_tone,
                    0.0 AS gap_mean,
                    NOW()
                FROM public.post_enrichment
                WHERE posted_at IS NOT NULL
                  AND platform IN ('youtube_video', 'instagram', 'linkedin', 'snapchat')
                GROUP BY CAST(posted_at AS DATE), platform
                ON CONFLICT (day, platform, layer) DO UPDATE SET
                    n_posts = EXCLUDED.n_posts,
                    n_scored = EXCLUDED.n_scored,
                    pos_pct = EXCLUDED.pos_pct,
                    neu_pct = EXCLUDED.neu_pct,
                    neg_pct = EXCLUDED.neg_pct,
                    net_sentiment = EXCLUDED.net_sentiment,
                    mean_tone = EXCLUDED.mean_tone,
                    updated_at = NOW()
                """
            )
        ).rowcount

        # Rollup daily YouTube audience ('comment') sentiment & author-vs-audience tone gap
        comment_rollup = conn.execute(
            text(
                """
                INSERT INTO public.audience_metrics_daily (
                    day, platform, layer, n_posts, n_scored,
                    pos_pct, neu_pct, neg_pct, net_sentiment, mean_tone, gap_mean, updated_at
                )
                SELECT
                    CAST(yc.published_at AS DATE) AS day,
                    'youtube_video' AS platform,
                    'comment' AS layer,
                    COUNT(DISTINCT yc.video_id) AS n_posts,
                    COUNT(*) AS n_scored,
                    ROUND((100.0 * COUNT(*) FILTER (WHERE ce.tone_score >= 0.15) / GREATEST(1, COUNT(*)))::numeric, 2) AS pos_pct,
                    ROUND((100.0 * COUNT(*) FILTER (WHERE ce.tone_score > -0.15 AND ce.tone_score < 0.15) / GREATEST(1, COUNT(*)))::numeric, 2) AS neu_pct,
                    ROUND((100.0 * COUNT(*) FILTER (WHERE ce.tone_score <= -0.15) / GREATEST(1, COUNT(*)))::numeric, 2) AS neg_pct,
                    ROUND((100.0 * (COUNT(*) FILTER (WHERE ce.tone_score >= 0.15) - COUNT(*) FILTER (WHERE ce.tone_score <= -0.15)) / GREATEST(1, COUNT(*)))::numeric, 2) AS net_sentiment,
                    ROUND(AVG(COALESCE(ce.tone_score, 0))::numeric, 4) AS mean_tone,
                    ROUND(AVG(COALESCE(ce.tone_score, 0) - COALESCE(pe.tone_score, 0))::numeric, 4) AS gap_mean,
                    NOW()
                FROM public.comment_enrichment ce
                JOIN public.youtube_comments yc ON yc.comment_id = ce.native_comment_id
                LEFT JOIN public.post_enrichment pe ON pe.post_uid = ce.post_uid
                WHERE ce.platform = 'youtube_video'
                  AND yc.published_at IS NOT NULL
                GROUP BY CAST(yc.published_at AS DATE)
                ON CONFLICT (day, platform, layer) DO UPDATE SET
                    n_posts = EXCLUDED.n_posts,
                    n_scored = EXCLUDED.n_scored,
                    pos_pct = EXCLUDED.pos_pct,
                    neu_pct = EXCLUDED.neu_pct,
                    neg_pct = EXCLUDED.neg_pct,
                    net_sentiment = EXCLUDED.net_sentiment,
                    mean_tone = EXCLUDED.mean_tone,
                    gap_mean = EXCLUDED.gap_mean,
                    updated_at = NOW()
                """
            )
        ).rowcount

    elapsed = round(time.time() - t0, 2)
    logger.info(
        "comment_enrichment completed: %d comments scored, %d post rollups, %d comment rollups in %.2fs",
        scored_comments, post_rollup, comment_rollup, elapsed,
    )
    return {
        "rows_affected": scored_comments + int(post_rollup or 0) + int(comment_rollup or 0),
        "comments_scored": scored_comments,
        "audience_post_days": int(post_rollup or 0),
        "audience_comment_days": int(comment_rollup or 0),
        "duration_sec": elapsed,
    }
