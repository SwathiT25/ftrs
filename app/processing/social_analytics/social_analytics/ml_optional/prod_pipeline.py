#!/usr/bin/env python3
"""
Production Pipeline — 100% Direct PostgreSQL Execution (Zero DuckDB / Parquet).
Computes real NLP, Virality, Statistical Trending, and Audience metrics directly
from shaktidb_social raw tables and writes directly into existing companion tables:
  - post_enrichment         (XLM-RoBERTa tone, readability, per-platform/age-band virality)
  - metrics_daily           (Stage-53 NB 28d baseline, BH q-values, Kleinberg bursts, EMA7-EMA21, Emergence)
  - alert_candidates        (Real FDR q < 0.05 volume surge alerts)
  - burst_episodes          (Real Kleinberg/CUSUM burst runs)
  - comment_enrichment      (XLM-RoBERTa comment/reply sentiment)
  - audience_metrics_daily  (Daily post/comment/reply net sentiment & audience gap)

Raw production crawler tables are strictly READ-ONLY and never modified.
"""
from __future__ import annotations

import argparse
import hashlib
import math
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import psycopg2
import psycopg2.extras

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import stats_v2 as S
from lib.pg import get_pg_connection
from lib.sentiment_model import (
    BATCH,
    MAX_CHARS,
    SENTIMENT_MODEL,
    label_probs,
    load_sentiment_pipeline,
    sentiment_to_continuous,
)

# Stage-53 statistical parameters (identical to 53_theme_metrics.py)
P_METRICS = {
    "baseline_window": 28,
    "baseline_min_days": 14,
    "baseline_min_mean": 0.5,
    "support_min_v": 3,
    "exposure_scale_cap": 3.0,
    "alpha_count": 1.0,
    "ema_fast": 7,
    "ema_slow": 21,
    "savgol_window": 5,
    "savgol_order": 2,
    "fdr_alpha": 0.05,
    "burst_s": 2.0,
    "burst_gamma": 1.0,
    "burst_cusum_h": 5.0,
    "burst_min_days": 21,
    "burst_min_total": 30,
    "burst_min_mean": 0.5,
    "w_surprise": 0.40,
    "w_accel": 0.25,
    "emergence_alert_pct": 0.90,
}

# Platform source SQL (read-only against raw crawler tables)
PLATFORM_QUERIES = {
    "twitter": """
        SELECT
            'twitter' AS platform,
            COALESCE(tweet_id::text, id::text) AS native_id,
            COALESCE(translated_text, text) AS text,
            posted_at,
            topic,
            subtopic,
            like_count AS likes,
            reply_count AS comments,
            retweet_count AS shares,
            impression_count::bigint AS views
        FROM twitter_posts
    """,
    "x_posts": """
        SELECT
            'twitter' AS platform,
            tweet_id::text AS native_id,
            COALESCE(translated_text, text) AS text,
            COALESCE(posted_at, created_at) AS posted_at,
            topic,
            subtopic,
            like_count AS likes,
            NULL::integer AS comments,
            NULL::integer AS shares,
            NULL::bigint AS views
        FROM x_posts
    """,
    "youtube_video": """
        SELECT
            'youtube_video' AS platform,
            video_id AS native_id,
            COALESCE(video_title, '') || E'\\n' || COALESCE(video_description, '') AS text,
            video_published_at AS posted_at,
            topic,
            subtopic,
            video_like_count AS likes,
            video_comment_count AS comments,
            NULL::integer AS shares,
            video_view_count AS views
        FROM youtube_videos
    """,
    "reddit": """
        SELECT
            'reddit' AS platform,
            id::text AS native_id,
            COALESCE(translated_text, text, body, title) AS text,
            posted_at,
            topic,
            subtopic,
            COALESCE(like_count, score) AS likes,
            comment_count AS comments,
            share_count AS shares,
            view_count::bigint AS views
        FROM reddit_posts
    """,
    "telegram": """
        SELECT
            'telegram' AS platform,
            COALESCE(message_id::text, id::text) AS native_id,
            COALESCE(translated_text, text) AS text,
            posted_at,
            topic,
            subtopic,
            NULL::integer AS likes,
            NULL::integer AS comments,
            forwards::integer AS shares,
            views::bigint AS views
        FROM telegram_posts
    """,
    "kashmirfight": """
        SELECT
            'kashmirfight' AS platform,
            COALESCE(message_id::text, id::text) AS native_id,
            COALESCE(translated_message_content, message_content) AS text,
            posted_at,
            topic,
            subtopic,
            NULL::integer AS likes,
            NULL::integer AS comments,
            NULL::integer AS shares,
            NULL::bigint AS views
        FROM kashmirfight_posts
    """,
    "instagram": """
        SELECT
            'instagram' AS platform,
            COALESCE(id::text, post_url) AS native_id,
            caption AS text,
            posted_at,
            topic,
            subtopic,
            likes_count AS likes,
            comment_count AS comments,
            shares_count AS shares,
            NULL::bigint AS views
        FROM instagram_posts
    """,
    "facebook": """
        SELECT
            'facebook' AS platform,
            COALESCE(post_id::text, url) AS native_id,
            post_text AS text,
            posted_time AS posted_at,
            topic,
            subtopic,
            reactions_count AS likes,
            comments_count AS comments,
            shares_count AS shares,
            NULL::bigint AS views
        FROM facebook_posts
    """,
    "facebook_profile": """
        SELECT
            'facebook' AS platform,
            COALESCE(post_id::text, id::text) AS native_id,
            COALESCE(translated_message, message) AS text,
            posted_time AS posted_at,
            topic,
            subtopic,
            reactions_count AS likes,
            comments_count AS comments,
            reshare_count AS shares,
            video_view_count::bigint AS views
        FROM facebook_profile_posts
    """,
    "tiktok": """
        SELECT
            'tiktok' AS platform,
            post_id::text AS native_id,
            COALESCE(translated_desc, "desc") AS text,
            to_timestamp(create_time) AS posted_at,
            topic,
            subtopic,
            digg_count AS likes,
            comment_count AS comments,
            share_count AS shares,
            play_count::bigint AS views
        FROM tiktok_posts
        WHERE create_time IS NOT NULL AND create_time > 0
    """,
    "mastodon": """
        SELECT
            'mastodon' AS platform,
            id::text AS native_id,
            COALESCE(translated_content_text, content_text) AS text,
            created_at AS posted_at,
            topic,
            subtopic,
            favourites_count AS likes,
            replies_count AS comments,
            reblogs_count AS shares,
            NULL::bigint AS views
        FROM mastodon_posts
    """,
    "truthsocial": """
        SELECT
            'truthsocial' AS platform,
            post_id::text AS native_id,
            COALESCE(translated_text_plain, text_plain) AS text,
            created_at AS posted_at,
            topic,
            subtopic,
            favourites_count AS likes,
            replies_count AS comments,
            reblogs_count AS shares,
            NULL::bigint AS views
        FROM truthsocial_posts
    """,
    "linkedin": """
        SELECT
            'linkedin' AS platform,
            COALESCE(post_id::text, id::text) AS native_id,
            COALESCE(translated_main_text, main_text, translated_title, title) AS text,
            posted_at,
            topic,
            subtopic,
            reaction_count AS likes,
            comment_count AS comments,
            reposts AS shares,
            NULL::bigint AS views
        FROM linkedin_posts
    """,
    "snapchat": """
        SELECT
            'snapchat' AS platform,
            id::text AS native_id,
            COALESCE(translated_title, title) AS text,
            posted_at,
            topic,
            subtopic,
            likes AS likes,
            comment_count AS comments,
            shares AS shares,
            view_count::bigint AS views
        FROM snapchat_posts
    """,
    "baidu_video": """
        SELECT
            'baidu_video' AS platform,
            id::text AS native_id,
            COALESCE(translated_title, title) AS text,
            COALESCE(posted_time, created_at) AS posted_at,
            topic,
            subtopic,
            likes AS likes,
            comment_count AS comments,
            share_count AS shares,
            view_count::bigint AS views
        FROM baidu_video_posts
    """,
    "baidu_tieba": """
        SELECT
            'baidu_tieba' AS platform,
            COALESCE(pid::text, tid::text, id::text) AS native_id,
            COALESCE(translated_content, content, translated_title, title) AS text,
            COALESCE(posted_time, created_at) AS posted_at,
            topic,
            subtopic,
            like_count AS likes,
            NULL::integer AS comments,
            NULL::integer AS shares,
            NULL::bigint AS views
        FROM baidu_tieba_posts
    """,
    "whatsapp": """
        SELECT
            'whatsapp' AS platform,
            COALESCE(message_id::text, id::text) AS native_id,
            COALESCE(translated_text, text) AS text,
            posted_at,
            topic,
            subtopic,
            NULL::integer AS likes,
            NULL::integer AS comments,
            NULL::integer AS shares,
            NULL::bigint AS views
        FROM whatsapp_posts
    """,
    "discord": """
        SELECT
            'discord' AS platform,
            COALESCE(message_id::text, id::text) AS native_id,
            COALESCE(translated_content, content) AS text,
            "timestamp" AS posted_at,
            topic,
            subtopic,
            NULL::integer AS likes,
            NULL::integer AS comments,
            NULL::integer AS shares,
            NULL::bigint AS views
        FROM discord_posts
    """,
    "rocketchat": """
        SELECT
            'rocketchat' AS platform,
            COALESCE(message_id::text, id::text) AS native_id,
            COALESCE(translated_text, text) AS text,
            posted_at,
            topic,
            subtopic,
            NULL::integer AS likes,
            NULL::integer AS comments,
            NULL::integer AS shares,
            NULL::bigint AS views
        FROM rocketchat_messages
    """,
    "pinterest": """
        SELECT
            'pinterest' AS platform,
            COALESCE(pin_id::text, id::text) AS native_id,
            COALESCE(translated_comment_text, comment_text, translated_title, title) AS text,
            posted_at,
            topic,
            subtopic,
            NULL::integer AS likes,
            comment_count AS comments,
            NULL::integer AS shares,
            NULL::bigint AS views
        FROM pinterest_posts
    """,
}


def _sha1_uid(platform: str, native_id: Any) -> str:
    raw = f"{platform}|{native_id}"
    return hashlib.sha1(raw.encode("utf-8", errors="replace")).hexdigest()


def _safe_float(v: Any) -> float | None:
    if v is None:
        return None
    try:
        fv = float(v)
        return fv if math.isfinite(fv) else None
    except Exception:
        return None


def compute_readability(text: str | None) -> float | None:
    if not text:
        return None
    words = text.split()
    if len(words) < 15:
        return None
    sentences = max(1, text.count(".") + text.count("!") + text.count("?"))
    w_per_s = len(words) / sentences
    score = 0.39 * w_per_s + 5.0
    return round(float(max(0.0, min(99.0, score))), 2)


def _select_device(prefer_cpu: bool = False) -> int:
    """Use GPU only if >= 2.5 GB VRAM is free; otherwise CPU so we never OOM shared GPUs."""
    if prefer_cpu:
        return -1
    try:
        import torch
        if torch.cuda.is_available():
            free_b, _ = torch.cuda.mem_get_info()
            if free_b >= 2.5 * (1024 ** 3):
                return 0
            print(f"  [device] GPU free VRAM is {free_b / 1024**3:.2f} GB (< 2.5 GB) -> using CPU", flush=True)
    except Exception:
        pass
    return -1


_SENT_PIPE = None


def _get_sentiment_pipe(prefer_cpu: bool = False):
    global _SENT_PIPE
    if _SENT_PIPE is None:
        dev = _select_device(prefer_cpu=prefer_cpu)
        print(f"  Loading {SENTIMENT_MODEL} on {'cuda:0' if dev == 0 else 'cpu'}...", flush=True)
        _SENT_PIPE = load_sentiment_pipeline(dev)
    return _SENT_PIPE


def _score_texts_xlm(texts: list[str], prefer_cpu: bool = False) -> list[tuple[float | None, str | None, float | None]]:
    """Score texts with XLM-RoBERTa -> list of (tone_score, sentiment_label, label_confidence)."""
    if not texts:
        return []
    pipe = _get_sentiment_pipe(prefer_cpu=prefer_cpu)
    out: list[tuple[float | None, str | None, float | None]] = []
    for i in range(0, len(texts), BATCH):
        chunk = [str(t)[:MAX_CHARS] for t in texts[i:i + BATCH]]
        try:
            preds = pipe(chunk)
            for p in preds:
                lp = label_probs(p)
                if lp is None:
                    out.append((None, None, None))
                else:
                    conf = max(lp["p_negative"], lp["p_neutral"], lp["p_positive"])
                    out.append((round(sentiment_to_continuous(p), 4), lp["label"], round(conf, 4)))
        except Exception:
            for t in chunk:
                try:
                    p = pipe([t])[0]
                    lp = label_probs(p)
                    if lp is None:
                        out.append((None, None, None))
                    else:
                        conf = max(lp["p_negative"], lp["p_neutral"], lp["p_positive"])
                        out.append((round(sentiment_to_continuous(p), 4), lp["label"], round(conf, 4)))
                except Exception:
                    out.append((None, None, None))
    return out


def _amplification_ratio(platform: str, views: int, likes: int, comments: int, shares: int) -> float | None:
    """Stage-24 platform-specific amplification ratio."""
    eng = likes + comments + shares
    if platform in ("telegram", "snapchat", "tiktok"):
        return shares / (views + 1.0) if views > 0 else (shares / (eng + 1.0) if eng > 0 else None)
    if platform == "twitter":
        return shares / (views + 1.0) if views > 0 else (shares / (eng + 1.0) if eng > 0 else None)
    if platform in ("truthsocial", "mastodon", "facebook"):
        return shares / (eng + 1.0) if eng > 0 else None
    if platform == "youtube_video":
        return (likes + comments) / (views + 1.0) if views > 0 else None
    if platform in ("instagram", "linkedin", "baidu_tieba"):
        return comments / (likes + 1.0) if (likes > 0 or comments > 0) else None
    return None


def _age_band(posted_at: datetime | None, ref_now: datetime) -> str:
    if posted_at is None:
        return "unknown"
    try:
        ts = posted_at if posted_at.tzinfo else posted_at.replace(tzinfo=timezone.utc)
        days = max(0.0, (ref_now - ts).total_seconds() / 86400.0)
    except Exception:
        return "unknown"
    if days <= 1:
        return "0-1d"
    if days <= 7:
        return "1-7d"
    if days <= 30:
        return "7-30d"
    return "30d+"


def run_post_enrichment(
    limit_per_plat: int | None = None,
    use_model: bool = True,
    rescore_tone: bool = False,
    prefer_cpu: bool = False,
):
    """Scan platform tables, compute real XLM-RoBERTa tone & Stage-24 virality percentiles, upsert into post_enrichment."""
    conn = get_pg_connection(read_only=False)
    write_cur = conn.cursor()
    print("=== Step 1: Post Enrichment (XLM-RoBERTa Tone + Per-Platform Virality -> PostgreSQL) ===", flush=True)
    t0 = time.time()
    ref_now = datetime.now(timezone.utc)

    # Load already-scored post_uids with real XLM-RoBERTa model so we only run the model incrementally
    already_scored: set[str] = set()
    if not rescore_tone:
        write_cur.execute("SELECT post_uid FROM post_enrichment WHERE tone_model = %s AND tone_valid = TRUE;", (SENTIMENT_MODEL,))
        already_scored = {r[0] for r in write_cur.fetchall()}
        print(f"  Incremental mode: {len(already_scored):,} posts already scored with {SENTIMENT_MODEL}.", flush=True)

    upsert_sql = """
        INSERT INTO post_enrichment (
            post_uid, platform, native_id, posted_at,
            tone_score, tone_valid, tone_model, hate_score, hate_valid,
            readability_score, word_count, topic, subtopic,
            virality_percentile, is_viral, viewless_engagement, has_engagement,
            enriched_at
        ) VALUES %s
        ON CONFLICT (post_uid) DO UPDATE SET
            topic = COALESCE(EXCLUDED.topic, post_enrichment.topic),
            subtopic = COALESCE(EXCLUDED.subtopic, post_enrichment.subtopic),
            tone_score = CASE WHEN EXCLUDED.tone_model IS NOT NULL THEN EXCLUDED.tone_score ELSE post_enrichment.tone_score END,
            tone_valid = CASE WHEN EXCLUDED.tone_model IS NOT NULL THEN EXCLUDED.tone_valid ELSE post_enrichment.tone_valid END,
            tone_model = COALESCE(EXCLUDED.tone_model, post_enrichment.tone_model),
            readability_score = COALESCE(EXCLUDED.readability_score, post_enrichment.readability_score),
            word_count = COALESCE(EXCLUDED.word_count, post_enrichment.word_count),
            virality_percentile = EXCLUDED.virality_percentile,
            is_viral = EXCLUDED.is_viral,
            viewless_engagement = EXCLUDED.viewless_engagement,
            has_engagement = EXCLUDED.has_engagement,
            enriched_at = NOW();
    """

    total_upserted = 0
    for platform, query in PLATFORM_QUERIES.items():
        try:
            read_conn = get_pg_connection(read_only=True)
            read_cur = read_conn.cursor()
            lim_sql = f"ORDER BY posted_at DESC NULLS LAST LIMIT {limit_per_plat}" if limit_per_plat else ""
            read_cur.execute(f"WITH src AS ({query}) SELECT * FROM src WHERE native_id IS NOT NULL {lim_sql};")
            rows = read_cur.fetchall()
            read_cur.close()
            read_conn.close()
            if not rows:
                continue

            # Deduplicate by post_uid and compute raw engagement / ratio / age band for percentile ranking
            records = []
            seen: set[str] = set()
            for r in rows:
                plat, nat_id, txt, posted_at, top, sub, likes, comms, shares, views = r
                if not nat_id:
                    continue
                p_uid = _sha1_uid(plat, nat_id)
                if p_uid in seen:
                    continue
                seen.add(p_uid)
                l_i, c_i, s_i, v_i = int(likes or 0), int(comms or 0), int(shares or 0), int(views or 0)
                eng = l_i + c_i + s_i
                activity = v_i if v_i > 0 else eng
                ratio = _amplification_ratio(plat, v_i, l_i, c_i, s_i)
                records.append({
                    "post_uid": p_uid, "platform": plat, "native_id": str(nat_id)[:128],
                    "text": txt, "posted_at": posted_at, "topic": top, "subtopic": sub,
                    "eng": eng, "views": v_i, "activity": activity, "has_eng": bool(v_i > 0 or eng > 0),
                    "ratio": ratio, "age_band": _age_band(posted_at, ref_now),
                })

            if not records:
                continue

            df = pd.DataFrame(records)
            # Compute Stage-24 per-(platform, age_band) virality_percentile & breakout is_viral
            df["virality_pct"] = np.nan
            for _, idx in df.groupby("age_band").groups.items():
                sub_r = df.loc[idx, "ratio"]
                valid_r = sub_r.dropna()
                if len(valid_r) >= 20:
                    df.loc[valid_r.index, "virality_pct"] = valid_r.rank(pct=True)

            pos_act = df.loc[df["activity"] > 0, "activity"]
            p90 = float(pos_act.quantile(0.90)) if len(pos_act) >= 10 else None
            p50 = float(pos_act.quantile(0.50)) if len(pos_act) >= 10 else None
            df["is_viral"] = False
            if p90 is not None and p50 is not None:
                df["is_viral"] = (
                    ((df["activity"] >= p90) & (df["activity"] > 0))
                    | ((df["virality_pct"] >= 0.80) & (df["activity"] >= p50) & (df["activity"] > 0))
                ).fillna(False)

            # Score sentiment incrementally with XLM-RoBERTa
            need_idx = [
                i for i, rec in enumerate(records)
                if use_model and rec["post_uid"] not in already_scored and rec["text"] and len(str(rec["text"]).strip()) >= 2
            ]
            scored_map: dict[int, tuple[float | None, str | None, float | None]] = {}
            if need_idx:
                texts_to_score = [str(records[i]["text"]) for i in need_idx]
                preds = _score_texts_xlm(texts_to_score, prefer_cpu=prefer_cpu)
                for idx_i, pred in zip(need_idx, preds):
                    scored_map[idx_i] = pred

            now_utc = datetime.now(timezone.utc)
            batch_data = []
            for i, rec in enumerate(records):
                tone_val = None
                tone_ok = False
                tone_mod = None
                if i in scored_map and scored_map[i][0] is not None:
                    tone_val = scored_map[i][0]
                    tone_ok = True
                    tone_mod = SENTIMENT_MODEL
                vp = _safe_float(df.at[i, "virality_pct"])
                vp_round = round(vp, 4) if vp is not None else None
                w_count = len(str(rec["text"]).split()) if rec["text"] else 0
                batch_data.append((
                    rec["post_uid"], rec["platform"], rec["native_id"], rec["posted_at"],
                    tone_val, tone_ok, tone_mod, None, False,
                    compute_readability(rec["text"]), w_count, rec["topic"], rec["subtopic"],
                    vp_round, bool(df.at[i, "is_viral"]), int(rec["eng"]), bool(rec["has_eng"]),
                    now_utc,
                ))

            for start in range(0, len(batch_data), 5000):
                psycopg2.extras.execute_values(write_cur, upsert_sql, batch_data[start:start + 5000], page_size=2500)
                conn.commit()

            total_upserted += len(batch_data)
            print(f"  -> {platform:18s}: {len(batch_data):7,d} upserted ({len(scored_map):,} newly XLM-scored)", flush=True)

        except Exception as e:
            conn.rollback()
            print(f"  Error processing {platform}: {e}", flush=True)

    write_cur.close()
    conn.close()
    print(f"Step 1 complete: {total_upserted:,} posts upserted in {time.time() - t0:.1f}s.", flush=True)


def _ema(s: pd.Series, span: int) -> pd.Series:
    return s.ewm(span=span, adjust=False, min_periods=1).mean()


def _series_stats(counts: np.ndarray, effort: np.ndarray) -> pd.DataFrame:
    """Exact Stage-53 statistical primitives via lib/stats_v2.py."""
    n = len(counts)
    a = P_METRICS["alpha_count"]
    log_rate = np.log(counts + a) - np.log(effort)
    growth_s = pd.Series(log_rate).diff()
    mom = _ema(growth_s.fillna(0.0), P_METRICS["ema_fast"]) - _ema(growth_s.fillna(0.0), P_METRICS["ema_slow"])
    accel = S.causal_savgol_deriv(log_rate, window=P_METRICS["savgol_window"], order=P_METRICS["savgol_order"], deriv=2)

    # 7-day rolling growth vs prior 7 days
    c_s = pd.Series(counts)
    r7 = c_s.rolling(7, min_periods=7).sum()
    p7 = r7.shift(7)
    growth_7d = np.where((p7 >= 10) & (r7 >= 20), (r7 - p7) / p7, np.nan)

    fits = S.trailing_baseline_fits(
        counts,
        window=P_METRICS["baseline_window"],
        min_days=P_METRICS["baseline_min_days"],
        min_mean=P_METRICS["baseline_min_mean"],
    )
    mu = np.full(n, np.nan)
    p_ex = np.full(n, np.nan)
    p_mid = np.full(n, np.nan)
    bdays = np.zeros(n, dtype=int)
    bmean = np.full(n, np.nan)

    for t, f in enumerate(fits):
        if f is None or not f.ok:
            continue
        lo = max(0, t - P_METRICS["baseline_window"])
        e_base = float(np.nanmean(effort[lo:t])) if t > lo else np.nan
        scale = 1.0
        if np.isfinite(e_base) and e_base > 0:
            scale = float(np.clip(effort[t] / e_base, 1.0 / P_METRICS["exposure_scale_cap"], P_METRICS["exposure_scale_cap"]))
        scale *= S.drift_factor(counts[lo:t])
        fa = S.NBFit(f.mu * scale, f.theta * scale if np.isfinite(f.theta) else f.theta, f.dist, f.method, f.n, f.var)
        mu[t], bdays[t], bmean[t] = fa.mu, f.n, f.mu
        p_ex[t] = S.exceedance_p(counts[t], fa, midp=False)
        p_mid[t] = S.exceedance_p(counts[t], fa, midp=True)

    ok = (bdays >= P_METRICS["baseline_min_days"]) & (bmean >= P_METRICS["baseline_min_mean"]) & (counts >= P_METRICS["support_min_v"])
    burst_ok = n >= P_METRICS["baseline_min_days"] and float(np.mean(counts)) >= P_METRICS["baseline_min_mean"]
    if burst_ok:
        br = S.detect_bursts(
            counts,
            baseline_mu=mu,
            min_days_kleinberg=P_METRICS["burst_min_days"],
            min_total_kleinberg=P_METRICS["burst_min_total"],
            min_mean_kleinberg=P_METRICS["burst_min_mean"],
            s=P_METRICS["burst_s"],
            gamma=P_METRICS["burst_gamma"],
            cusum_h=P_METRICS["burst_cusum_h"],
        )
        bstate = np.asarray(br.state, dtype=float)
        bint = np.asarray(br.intensity, dtype=float)
    else:
        bstate = np.zeros(n, dtype=float)
        bint = np.full(n, np.nan)

    return pd.DataFrame({
        "v": counts,
        "effort": effort,
        "growth": growth_s.to_numpy(),
        "growth_7d": growth_7d,
        "momentum": mom.to_numpy(),
        "accel": accel,
        "surprise_p": p_ex,
        "_p_fdr": p_mid,
        "surprise": S.surprise_from_p(p_ex),
        "support_ok": ok,
        "burst_state": bstate,
        "burst_intensity": bint,
    })


def run_metrics_aggregation(window_start: str = "2026-01-01"):
    """Compute real Stage-53 statistical metrics from PostgreSQL post_enrichment and upsert metrics_daily, alert_candidates, burst_episodes."""
    print("\n=== Step 2: Real Stage-53 Statistical Metrics (metrics_daily, alert_candidates, burst_episodes -> PostgreSQL) ===", flush=True)
    t0 = time.time()
    read_conn = get_pg_connection(read_only=True)
    cur = read_conn.cursor()

    # Fetch daily grouped counts + tone/readability/engagement aggregates from post_enrichment
    cur.execute("""
        SELECT
            CAST(posted_at AS DATE) AS day,
            COALESCE(NULLIF(BTRIM(topic), ''), 'unassigned') AS topic,
            COALESCE(BTRIM(subtopic), '') AS subtopic,
            platform,
            COUNT(*) AS v,
            AVG(CASE WHEN tone_valid THEN tone_score END) AS tone_mean,
            AVG(CASE WHEN hate_valid THEN hate_score END) AS hate_mean,
            AVG(readability_score) AS readability_mean,
            SUM(COALESCE(viewless_engagement, 0)) AS sum_eng
        FROM post_enrichment
        WHERE posted_at IS NOT NULL
          AND CAST(posted_at AS DATE) >= %s
          AND CAST(posted_at AS DATE) <= CURRENT_DATE + 1
        GROUP BY 1, 2, 3, 4;
    """, (window_start,))
    rows = cur.fetchall()
    cur.close()
    read_conn.close()

    if not rows:
        print("  No post_enrichment rows found in window.", flush=True)
        return

    df = pd.DataFrame(rows, columns=[
        "day", "topic", "subtopic", "platform", "v", "tone_mean", "hate_mean", "readability_mean", "sum_eng"
    ])
    df["v"] = df["v"].astype(float)
    df["sum_eng"] = df["sum_eng"].astype(float)

    # Exposure per (platform, day) = total posts on that platform that day (including unassigned)
    expo_df = df.groupby(["platform", "day"])["v"].sum()
    days_by_plat = {plat: sorted(g.index.get_level_values("day").unique()) for plat, g in expo_df.groupby(level="platform")}

    # Compute series stats per (topic, subtopic, platform)
    parts = []
    agg_lookup = df.set_index(["topic", "subtopic", "platform", "day"])[
        ["tone_mean", "hate_mean", "readability_mean", "sum_eng"]
    ]

    for (top, sub, plat), g in df.groupby(["topic", "subtopic", "platform"]):
        cal = days_by_plat.get(plat)
        if not cal:
            continue
        first_day = g["day"].min()
        cal_use = [d for d in cal if d >= first_day]
        if not cal_use:
            continue
        v_series = g.set_index("day")["v"].reindex(cal_use).fillna(0.0).to_numpy(dtype=float)
        e_series = expo_df.loc[plat].reindex(cal_use).fillna(1.0).to_numpy(dtype=float).clip(min=1.0)
        st = _series_stats(v_series, e_series)
        st.insert(0, "day", cal_use)
        st.insert(1, "topic", top)
        st.insert(2, "subtopic", sub)
        st.insert(3, "platform", plat)
        # Keep only days where V > 0 so metrics_daily doesn't explode with empty zero-rows
        st = st[st["v"] > 0]
        if not st.empty:
            parts.append(st)

    if not parts:
        print("  No active series generated.", flush=True)
        return

    panel = pd.concat(parts, ignore_index=True)

    # Benjamini-Hochberg FDR across all tested series on each day
    panel["surprise_q"] = np.nan
    gated = panel["support_ok"] & panel["_p_fdr"].notna()
    for _, idx in panel.loc[gated].groupby("day").groups.items():
        panel.loc[list(idx), "surprise_q"] = S.bh_qvalues(panel.loc[list(idx), "_p_fdr"].to_numpy(dtype=float))

    panel["alert_flag"] = (panel["surprise_q"] < P_METRICS["fdr_alpha"]).fillna(False)
    for col in ("surprise", "surprise_p", "surprise_q", "accel", "momentum"):
        panel.loc[~panel["support_ok"], col] = np.nan

    # Rank-blended Emergence score (0.40 surprise + 0.25 accel)
    r1 = S.rank_pct(panel["surprise"].to_numpy(dtype=float))
    r2 = S.rank_pct(panel["accel"].to_numpy(dtype=float))
    both = np.isfinite(r1) & np.isfinite(r2) & panel["support_ok"].to_numpy()
    w_sum = P_METRICS["w_surprise"] + P_METRICS["w_accel"]
    panel["emergence_score"] = np.where(
        both,
        (P_METRICS["w_surprise"] * np.nan_to_num(r1) + P_METRICS["w_accel"] * np.nan_to_num(r2)) / w_sum,
        np.nan,
    )
    finite_em = panel["emergence_score"].dropna()
    thr = float(np.nanquantile(finite_em, P_METRICS["emergence_alert_pct"])) if len(finite_em) else 1.0
    panel["emergence_flag"] = ((panel["emergence_score"] >= thr) & (panel["surprise_q"] < P_METRICS["fdr_alpha"])).fillna(False)

    # Join back tone_mean, hate_mean, readability_mean, engagement_proxy
    panel = panel.join(agg_lookup, on=["topic", "subtopic", "platform", "day"])
    panel["v_rate"] = panel["v"] / panel["effort"].clip(lower=1.0)
    panel["engagement_proxy"] = np.log1p(panel["sum_eng"].fillna(0.0).clip(lower=0.0))

    now_utc = datetime.now(timezone.utc)
    upsert_rows = []
    for r in panel.itertuples(index=False):
        upsert_rows.append((
            r.day, r.topic, r.subtopic, r.platform,
            int(r.v), _safe_float(r.v_rate), int(r.effort),
            _safe_float(r.growth), _safe_float(r.growth_7d),
            _safe_float(r.momentum), _safe_float(r.accel),
            _safe_float(r.surprise_q), bool(r.alert_flag),
            _safe_float(r.emergence_score), bool(r.emergence_flag),
            int(r.burst_state) if np.isfinite(r.burst_state) else 0,
            _safe_float(r.burst_intensity),
            _safe_float(r.tone_mean), _safe_float(r.hate_mean), _safe_float(r.readability_mean),
            _safe_float(r.engagement_proxy), now_utc,
        ))

    write_conn = get_pg_connection(read_only=False)
    wcur = write_conn.cursor()

    upsert_sql = """
        INSERT INTO metrics_daily (
            day, topic, subtopic, platform,
            v, v_rate, effort, growth, growth_7d, momentum, accel,
            surprise_q, alert_flag, emergence_score, emergence_flag,
            burst_state, burst_intensity, tone_mean, hate_mean, readability_mean,
            engagement_proxy, updated_at
        ) VALUES %s
        ON CONFLICT (day, topic, subtopic, platform) DO UPDATE SET
            v = EXCLUDED.v,
            v_rate = EXCLUDED.v_rate,
            effort = EXCLUDED.effort,
            growth = EXCLUDED.growth,
            growth_7d = EXCLUDED.growth_7d,
            momentum = EXCLUDED.momentum,
            accel = EXCLUDED.accel,
            surprise_q = EXCLUDED.surprise_q,
            alert_flag = EXCLUDED.alert_flag,
            emergence_score = EXCLUDED.emergence_score,
            emergence_flag = EXCLUDED.emergence_flag,
            burst_state = EXCLUDED.burst_state,
            burst_intensity = EXCLUDED.burst_intensity,
            tone_mean = EXCLUDED.tone_mean,
            hate_mean = EXCLUDED.hate_mean,
            readability_mean = EXCLUDED.readability_mean,
            engagement_proxy = EXCLUDED.engagement_proxy,
            updated_at = NOW();
    """
    for start in range(0, len(upsert_rows), 5000):
        psycopg2.extras.execute_values(wcur, upsert_sql, upsert_rows[start:start + 5000], page_size=2500)
        write_conn.commit()

    # Sync alert_candidates from real alert_flag = TRUE rows
    wcur.execute("DELETE FROM alert_candidates WHERE metric_key = 'volume_surge_nb';")
    alerts_df = panel[panel["alert_flag"]].sort_values("surprise_q").head(500)
    if not alerts_df.empty:
        alert_rows = []
        for r in alerts_df.itertuples(index=False):
            sq = float(r.surprise_q)
            sev = "critical" if sq < 0.001 else ("high" if sq < 0.01 else "medium")
            alert_rows.append((
                r.day, r.topic, r.platform, "volume_surge_nb", float(r.v), sq, sev,
                f"NB 28d surge on {r.platform}: {int(r.v)} posts (q={sq:.4f})",
                int(r.v), now_utc,
            ))
        psycopg2.extras.execute_values(
            wcur,
            """INSERT INTO alert_candidates
               (day, topic, platform, metric_key, value, surprise_q, severity, rationale, support_n, created_at)
               VALUES %s;""",
            alert_rows,
            page_size=500,
        )
        write_conn.commit()

    # Sync burst_episodes from real burst_state > 0 runs
    burst_df = panel[panel["burst_state"] > 0]
    burst_rows = []
    if not burst_df.empty:
        for (top, plat), g in burst_df.groupby(["topic", "platform"]):
            g = g.sort_values("day")
            peak_row = g.loc[g["v"].idxmax()]
            s_day, e_day, p_day = g["day"].min(), g["day"].max(), peak_row["day"]
            n_days = max(1, (e_day - s_day).days + 1)
            ep_id = hashlib.md5(f"{top}|{plat}|{s_day}".encode()).hexdigest()
            burst_rows.append((
                ep_id, top, plat, s_day, p_day, e_day,
                int(peak_row["v"]), int(g["v"].sum()), n_days,
                _safe_float(g["growth"].mean()) or 0.0, None, None, None, now_utc,
            ))
        psycopg2.extras.execute_values(
            wcur,
            """INSERT INTO burst_episodes
               (episode_id, topic, platform, start_day, peak_day, end_day, peak_v, total_v, n_days,
                onset_slope, decay_lambda, half_life_days, r2, created_at)
               VALUES %s
               ON CONFLICT (episode_id) DO UPDATE SET
                 peak_day = EXCLUDED.peak_day, end_day = EXCLUDED.end_day,
                 peak_v = EXCLUDED.peak_v, total_v = EXCLUDED.total_v, n_days = EXCLUDED.n_days;""",
            burst_rows,
            page_size=500,
        )
        write_conn.commit()

    wcur.close()
    write_conn.close()
    print(
        f"Step 2 complete: {len(upsert_rows):,} metrics_daily rows, "
        f"{len(alerts_df):,} real NB alerts, {len(burst_rows):,} burst episodes in {time.time() - t0:.1f}s.",
        flush=True,
    )


def _extract_json_comments(
    read_cur,
    platform: str,
    sql: str,
    already_uids: set[str],
    limit: int | None = None,
) -> list[tuple[str, str, str, str, str, bool]]:
    """Extract incremental (comment_uid, post_uid, platform, native_comment_id, text, is_reply) from JSONB comment columns."""
    read_cur.execute(sql)
    rows = read_cur.fetchall()
    out: list[tuple[str, str, str, str, str, bool]] = []
    seen: set[str] = set()
    for post_nat_id, payload in rows:
        if not post_nat_id or not isinstance(payload, list):
            continue
        p_uid = _sha1_uid(platform, post_nat_id)
        for item in payload:
            if not isinstance(item, dict):
                continue
            txt = (item.get("translated_text") or item.get("text") or "").strip()
            if len(txt) >= 2:
                raw_cid = item.get("comment_id") or item.get("id")
                if raw_cid:
                    nat_cid = str(raw_cid)[:128]
                else:
                    nat_cid = hashlib.sha1(
                        f"{post_nat_id}|{item.get('author', '')}|{txt}|{item.get('date') or item.get('published_at') or ''}".encode(
                            "utf-8", errors="replace"
                        )
                    ).hexdigest()[:40]
                c_uid = _sha1_uid(f"{platform}_comment", f"{post_nat_id}|{nat_cid}")
                if c_uid not in already_uids and c_uid not in seen:
                    seen.add(c_uid)
                    out.append((c_uid, p_uid, platform, nat_cid, txt, False))
                    if limit and len(out) >= limit:
                        return out
            # Nested replies (Instagram)
            replies = item.get("replies")
            if isinstance(replies, list):
                for rep in replies:
                    if not isinstance(rep, dict):
                        continue
                    rtxt = (rep.get("translated_text") or rep.get("text") or "").strip()
                    if len(rtxt) < 2:
                        continue
                    raw_rid = rep.get("comment_id") or rep.get("id")
                    nat_rid = (
                        str(raw_rid)[:128]
                        if raw_rid
                        else hashlib.sha1(f"{post_nat_id}|reply|{rtxt}".encode("utf-8", errors="replace")).hexdigest()[:40]
                    )
                    r_uid = _sha1_uid(f"{platform}_reply", f"{post_nat_id}|{nat_rid}")
                    if r_uid not in already_uids and r_uid not in seen:
                        seen.add(r_uid)
                        out.append((r_uid, p_uid, platform, nat_rid, rtxt, True))
                        if limit and len(out) >= limit:
                            return out
    return out


def run_comment_enrichment_and_audience(
    limit: int | None = None,
    use_model: bool = True,
    prefer_cpu: bool = False,
):
    """Incrementally score new comments across YouTube, Instagram, LinkedIn, and Snapchat into comment_enrichment, then roll up audience_metrics_daily in PG."""
    print("\n=== Step 3: Comment Enrichment (YouTube, Instagram, LinkedIn, Snapchat -> PostgreSQL) ===", flush=True)
    t0 = time.time()
    write_conn = get_pg_connection(read_only=False)
    wcur = write_conn.cursor()

    # Load existing comment_uids for incremental skipping
    wcur.execute("SELECT comment_uid FROM comment_enrichment;")
    already_uids = {r[0] for r in wcur.fetchall()}
    print(f"  Existing comment_enrichment rows: {len(already_uids):,}", flush=True)

    upsert_sql = """
        INSERT INTO comment_enrichment (
            comment_uid, post_uid, platform, native_comment_id,
            is_reply, sentiment_label, label_confidence, tone_score, scored_at
        ) VALUES %s
        ON CONFLICT (comment_uid) DO NOTHING;
    """

    candidates: list[tuple[str, str, str, str, str, bool]] = []
    read_conn = get_pg_connection(read_only=True)
    rcur = read_conn.cursor()

    # 1. YouTube comments (separate table)
    lim_sql = f"LIMIT {limit}" if limit else ""
    rcur.execute(f"""
        SELECT yc.comment_id, yc.video_id,
               COALESCE(yc.translated_comment_text, yc.comment_text) AS text,
               COALESCE(yc.is_reply, false) AS is_reply
        FROM youtube_comments yc
        WHERE yc.comment_id IS NOT NULL
          AND NOT EXISTS (
              SELECT 1 FROM comment_enrichment ce
              WHERE ce.native_comment_id = yc.comment_id AND ce.platform IN ('youtube', 'youtube_video')
          )
        ORDER BY yc.published_at DESC NULLS LAST
        {lim_sql};
    """)
    yt_added = 0
    for c_id, v_id, txt, is_reply in rcur.fetchall():
        txt_s = (txt or "").strip()
        if len(txt_s) < 2:
            continue
        c_uid = _sha1_uid("youtube_comment", c_id)
        if c_uid in already_uids:
            continue
        p_uid = _sha1_uid("youtube_video", v_id) if v_id else None
        candidates.append((c_uid, p_uid, "youtube_video", str(c_id)[:128], txt_s, bool(is_reply)))
        yt_added += 1
    print(f"  [youtube_video] {yt_added:,} new comments queued", flush=True)

    # 2. Instagram, LinkedIn, Snapchat comments (JSONB arrays inside post tables)
    post_lim = f"LIMIT {max(200, limit * 5)}" if limit else ""
    json_sources = [
        (
            "instagram",
            f"""SELECT COALESCE(id::text, post_url), comments_data
                FROM instagram_posts
                WHERE CASE WHEN jsonb_typeof(comments_data) = 'array' THEN jsonb_array_length(comments_data) ELSE 0 END > 0
                ORDER BY posted_at DESC NULLS LAST {post_lim};""",
        ),
        (
            "linkedin",
            f"""SELECT COALESCE(post_id::text, id::text), comments
                FROM linkedin_posts
                WHERE CASE WHEN jsonb_typeof(comments) = 'array' THEN jsonb_array_length(comments) ELSE 0 END > 0
                ORDER BY posted_at DESC NULLS LAST {post_lim};""",
        ),
        (
            "snapchat",
            f"""SELECT id::text, top_comments
                FROM snapchat_posts
                WHERE CASE WHEN jsonb_typeof(top_comments) = 'array' THEN jsonb_array_length(top_comments) ELSE 0 END > 0
                ORDER BY posted_at DESC NULLS LAST {post_lim};""",
        ),
    ]
    for plat, sql in json_sources:
        try:
            extracted = _extract_json_comments(rcur, plat, sql, already_uids, limit=limit)
            candidates.extend(extracted)
            print(f"  [{plat:13s}] {len(extracted):,} new comments queued", flush=True)
        except Exception as e:
            read_conn.rollback()
            print(f"  [{plat:13s}] skipped: {e}", flush=True)

    rcur.close()
    read_conn.close()

    if candidates and use_model:
        print(f"  Scoring {len(candidates):,} total new comments with {SENTIMENT_MODEL}...", flush=True)
        preds = _score_texts_xlm([c[4] for c in candidates], prefer_cpu=prefer_cpu)
        now_utc = datetime.now(timezone.utc)
        batch = []
        for (c_uid, p_uid, plat, nat_cid, _, is_reply), (tone, lab, conf) in zip(candidates, preds):
            if tone is None:
                continue
            batch.append((c_uid, p_uid, plat, nat_cid, is_reply, lab, conf, tone, now_utc))
        for start in range(0, len(batch), 5000):
            psycopg2.extras.execute_values(wcur, upsert_sql, batch[start:start + 5000], page_size=2500)
            write_conn.commit()
        print(f"  -> Inserted {len(batch):,} new comment_enrichment rows across all platforms.", flush=True)
    else:
        print(f"  No new comments scored (queued={len(candidates):,}, use_model={use_model}).", flush=True)

    # Roll up audience_metrics_daily directly in PostgreSQL from post_enrichment + comment_enrichment
    wcur.execute("""
        WITH joined AS (
            SELECT
                CAST(COALESCE(pe.posted_at, ce.scored_at) AS DATE) AS day,
                CASE WHEN ce.platform = 'youtube' THEN 'youtube_video' ELSE ce.platform END AS platform,
                CASE WHEN ce.is_reply THEN 'reply' ELSE 'comment' END AS layer,
                ce.post_uid,
                ce.tone_score AS c_tone,
                ce.sentiment_label,
                pe.tone_score AS p_tone
            FROM comment_enrichment ce
            LEFT JOIN post_enrichment pe ON pe.post_uid = ce.post_uid
            WHERE ce.tone_score IS NOT NULL
        )
        INSERT INTO audience_metrics_daily (
            day, platform, layer, n_posts, n_scored,
            pos_pct, neu_pct, neg_pct, net_sentiment, mean_tone, gap_mean, updated_at
        )
        SELECT
            day, platform, layer,
            COUNT(DISTINCT post_uid) AS n_posts,
            COUNT(*) AS n_scored,
            ROUND((100.0 * AVG(CASE WHEN sentiment_label = 'positive' THEN 1.0 ELSE 0.0 END))::numeric, 2)::float AS pos_pct,
            ROUND((100.0 * AVG(CASE WHEN sentiment_label = 'neutral'  THEN 1.0 ELSE 0.0 END))::numeric, 2)::float AS neu_pct,
            ROUND((100.0 * AVG(CASE WHEN sentiment_label = 'negative' THEN 1.0 ELSE 0.0 END))::numeric, 2)::float AS neg_pct,
            ROUND((100.0 * (
                AVG(CASE WHEN sentiment_label = 'positive' THEN 1.0 ELSE 0.0 END) -
                AVG(CASE WHEN sentiment_label = 'negative' THEN 1.0 ELSE 0.0 END)
            ))::numeric, 2)::float AS net_sentiment,
            ROUND(AVG(c_tone)::numeric, 4)::float AS mean_tone,
            ROUND(AVG(CASE WHEN p_tone IS NOT NULL THEN (c_tone - p_tone) END)::numeric, 4)::float AS gap_mean,
            NOW() AS updated_at
        FROM joined
        WHERE day IS NOT NULL
        GROUP BY day, platform, layer
        HAVING COUNT(*) >= 1
        ON CONFLICT (day, platform, layer) DO UPDATE SET
            n_posts = EXCLUDED.n_posts,
            n_scored = EXCLUDED.n_scored,
            pos_pct = EXCLUDED.pos_pct,
            neu_pct = EXCLUDED.neu_pct,
            neg_pct = EXCLUDED.neg_pct,
            net_sentiment = EXCLUDED.net_sentiment,
            mean_tone = EXCLUDED.mean_tone,
            gap_mean = EXCLUDED.gap_mean,
            updated_at = NOW();
    """)
    write_conn.commit()
    wcur.execute("SELECT COUNT(*) FROM audience_metrics_daily;")
    aud_cnt = wcur.fetchone()[0]
    wcur.close()
    write_conn.close()
    print(f"Step 3 complete: audience_metrics_daily has {aud_cnt:,} rows in {time.time() - t0:.1f}s.", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Direct PostgreSQL Production Analytics Pipeline (Zero DuckDB)")
    parser.add_argument("--posts", action="store_true", help="Run post enrichment (XLM-RoBERTa + Stage-24 virality)")
    parser.add_argument("--metrics", action="store_true", help="Run Stage-53 metrics_daily + alerts + bursts")
    parser.add_argument("--comments", action="store_true", help="Run comment enrichment + audience_metrics_daily rollup")
    parser.add_argument("--all", action="store_true", help="Run all stages end-to-end")
    parser.add_argument("--limit", type=int, default=None, help="Limit rows per platform (for quick test runs)")
    parser.add_argument("--no-model", action="store_true", help="Skip XLM-RoBERTa inference (update virality/topics only)")
    parser.add_argument("--rescore-tone", action="store_true", help="Re-score posts even if already scored by XLM-RoBERTa")
    parser.add_argument("--cpu", action="store_true", help="Force CPU for XLM-RoBERTa")
    parser.add_argument("--window-start", default="2026-01-01", help="Start date for metrics_daily aggregation")
    args = parser.parse_args()

    run_all = args.all or not any([args.posts, args.metrics, args.comments])
    if run_all or args.posts:
        run_post_enrichment(
            limit_per_plat=args.limit,
            use_model=not args.no_model,
            rescore_tone=args.rescore_tone,
            prefer_cpu=args.cpu,
        )
    if run_all or args.metrics:
        run_metrics_aggregation(window_start=args.window_start)
    if run_all or args.comments:
        run_comment_enrichment_and_audience(
            limit=args.limit,
            use_model=not args.no_model,
            prefer_cpu=args.cpu,
        )

    print("\n[SUCCESS] Direct PostgreSQL production pipeline complete (zero DuckDB).", flush=True)
