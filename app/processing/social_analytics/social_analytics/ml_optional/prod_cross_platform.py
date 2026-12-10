#!/usr/bin/env python3
"""
Production Cross-Platform Pipeline — 100% Direct PostgreSQL Execution (Zero DuckDB).
Populates all 6 existing cross-platform tables in shaktidb_social:
  Tier 1 (Same Text):       cross_platform_stories, cross_platform_posts
  Tier 2 (Shared Links):    cross_platform_url_links, cross_platform_url_posts
  Tier 3 (Similar Meaning): cross_platform_semantic_events, cross_platform_semantic_posts

Raw production crawler tables are strictly READ-ONLY and never modified.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import psycopg2
import psycopg2.extras

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.pg import get_pg_connection

# Stage-19 URL normalisation constants (identical to 19_cross_platform_reach.py)
URL_RE = re.compile(r'https?://[^\s)\]>"]+', re.IGNORECASE)
_TRACKING = ("utm_", "at_", "fbclid", "gclid", "igshid", "mc_", "ref_", "ref=", "source=", "s=", "t=")
URL_DENY_HOSTS = {
    "creativecommons.org", "t.me", "wa.me", "chat.whatsapp.com", "whatsapp.com",
    "forms.gle", "rzp.io", "paypal.com", "paypal.me", "facebook.com", "instagram.com",
    "twitter.com", "x.com", "linkedin.com", "youtube.com", "youtu.be", "tiktok.com",
    "play.google.com", "apps.apple.com", "sng.link", "timesofindia.sng.link",
    "onelink.me", "app.link", "page.link", "adj.st", "smart.link",
}
URL_SHORTENERS = {
    "tinyurl.com", "bit.ly", "lnkd.in", "is.gd", "t.co", "ow.ly", "goo.gl",
    "buff.ly", "rb.gy", "cutt.ly", "shorturl.at",
}
URL_MIN_PATH = 12
URL_MAX_SPREAD_DAYS = 21

# Stage-20 Semantic matching constants
SEM_SIM_THRESHOLD = 0.85
SEM_HIGH_THRESHOLD = 0.90
SEM_MAX_DAYS = 3.0

BASE_POSTS_SQL = """
    SELECT 'twitter' AS platform, COALESCE(tweet_id::text, id::text) AS native_id,
           COALESCE(translated_text, text) AS text, posted_at,
           COALESCE(like_count, 0) + COALESCE(reply_count, 0) + COALESCE(retweet_count, 0) AS engagement,
           COALESCE(impression_count, 0)::bigint AS views
    FROM twitter_posts WHERE text IS NOT NULL AND LENGTH(TRIM(text)) >= 35
    UNION ALL
    SELECT 'reddit' AS platform, id::text AS native_id,
           COALESCE(translated_text, text, body, title) AS text, posted_at,
           COALESCE(like_count, score, 0) + COALESCE(comment_count, 0) + COALESCE(share_count, 0) AS engagement,
           COALESCE(view_count, 0)::bigint AS views
    FROM reddit_posts WHERE LENGTH(TRIM(COALESCE(text, body, title, ''))) >= 35
    UNION ALL
    SELECT 'telegram' AS platform, COALESCE(message_id::text, id::text) AS native_id,
           COALESCE(translated_text, text) AS text, posted_at,
           COALESCE(forwards, 0) AS engagement, COALESCE(views, 0)::bigint AS views
    FROM telegram_posts WHERE text IS NOT NULL AND LENGTH(TRIM(text)) >= 35
    UNION ALL
    SELECT 'youtube_video' AS platform, video_id AS native_id,
           COALESCE(video_title, '') || E'\\n' || COALESCE(video_description, '') AS text, video_published_at AS posted_at,
           COALESCE(video_like_count, 0) + COALESCE(video_comment_count, 0) AS engagement,
           COALESCE(video_view_count, 0)::bigint AS views
    FROM youtube_videos WHERE (video_title IS NOT NULL OR video_description IS NOT NULL)
    UNION ALL
    SELECT 'facebook' AS platform, COALESCE(post_id::text, url) AS native_id,
           post_text AS text, posted_time AS posted_at,
           COALESCE(reactions_count, 0) + COALESCE(comments_count, 0) + COALESCE(shares_count, 0) AS engagement,
           0::bigint AS views
    FROM facebook_posts WHERE post_text IS NOT NULL AND LENGTH(TRIM(post_text)) >= 35
    UNION ALL
    SELECT 'instagram' AS platform, COALESCE(id::text, post_url) AS native_id,
           caption AS text, posted_at,
           COALESCE(likes_count, 0) + COALESCE(comment_count, 0) + COALESCE(shares_count, 0) AS engagement,
           0::bigint AS views
    FROM instagram_posts WHERE caption IS NOT NULL AND LENGTH(TRIM(caption)) >= 35
    UNION ALL
    SELECT 'kashmirfight' AS platform, COALESCE(message_id::text, id::text) AS native_id,
           COALESCE(translated_message_content, message_content) AS text, posted_at,
           0 AS engagement, 0::bigint AS views
    FROM kashmirfight_posts WHERE LENGTH(TRIM(COALESCE(translated_message_content, message_content, ''))) >= 35
    UNION ALL
    SELECT 'tiktok' AS platform, post_id::text AS native_id,
           COALESCE(translated_desc, "desc") AS text, to_timestamp(create_time) AS posted_at,
           COALESCE(digg_count, 0) + COALESCE(comment_count, 0) + COALESCE(share_count, 0) AS engagement,
           COALESCE(play_count, 0)::bigint AS views
    FROM tiktok_posts WHERE create_time IS NOT NULL AND create_time > 0 AND LENGTH(TRIM(COALESCE(translated_desc, "desc", ''))) >= 35
"""


def _sha1_uid(platform: str, native_id: Any) -> str:
    return hashlib.sha1(f"{platform}|{native_id}".encode("utf-8", errors="replace")).hexdigest()


def _normalise_url(u: str) -> tuple[str | None, str | None, str | None]:
    u = re.sub(r"#.*$", "", u.strip().lower()).rstrip("/.,;:!?'\"")
    m = re.match(r"^https?://(?:www\.)?([^/?]+)([^?]*)(?:\?(.*))?$", u)
    if not m:
        return None, None, None
    host, path, query = m.group(1), m.group(2).rstrip("/"), m.group(3) or ""
    keep = [q for q in query.split("&") if q and not q.startswith(_TRACKING)]
    full = f"{host}{path}" + (("?" + "&".join(sorted(keep))) if keep else "")
    return full, host, path + (("?" + "&".join(keep)) if keep else "")


def run_tier1_same_text(limit_stories: int = 250):
    """Tier 1: Exact normalized text clusters -> cross_platform_stories + cross_platform_posts."""
    print("\n=== Tier 1: Cross-Platform Same-Text Stories (-> PostgreSQL) ===", flush=True)
    t0 = time.time()
    rconn = get_pg_connection(read_only=True)
    rcur = rconn.cursor()

    query = f"""
    WITH base_posts AS ({BASE_POSTS_SQL}),
    cleaned AS (
        SELECT
            platform, native_id, posted_at, engagement, views,
            TRIM(LOWER(REGEXP_REPLACE(LEFT(text, 200), '\\s+', ' ', 'g'))) AS norm_text,
            LEFT(text, 220) AS raw_snippet
        FROM base_posts
        WHERE posted_at IS NOT NULL AND native_id IS NOT NULL
    ),
    clusters AS (
        SELECT
            MD5(norm_text) AS story_id,
            norm_text,
            MIN(raw_snippet) AS snippet,
            COUNT(DISTINCT platform) AS n_platforms,
            COUNT(*) AS n_posts,
            COUNT(DISTINCT platform || '|' || native_id) AS n_unique_posts,
            MIN(posted_at) AS origin_time,
            MAX(posted_at) AS latest_time,
            (ARRAY_AGG(platform ORDER BY posted_at ASC))[1] AS origin_platform,
            ARRAY_AGG(DISTINCT platform) AS platforms,
            SUM(engagement)::bigint AS total_engagement,
            SUM(views)::bigint AS observed_views
        FROM cleaned
        WHERE LENGTH(norm_text) >= 40
        GROUP BY norm_text
        HAVING COUNT(DISTINCT platform) >= 2
        ORDER BY n_platforms DESC, observed_views DESC, total_engagement DESC, n_posts DESC
        LIMIT %s
    )
    SELECT
        c.story_id, c.snippet, c.n_platforms, c.n_posts, c.n_unique_posts,
        c.origin_platform, c.origin_time,
        ROUND(EXTRACT(EPOCH FROM (c.latest_time - c.origin_time)) / 3600.0, 1)::float AS spread_h,
        c.platforms, c.total_engagement, c.observed_views,
        cl.platform AS post_platform, cl.native_id AS post_native_id, cl.posted_at AS post_time
    FROM clusters c
    JOIN cleaned cl ON cl.norm_text = c.norm_text;
    """
    rcur.execute(query, (limit_stories,))
    rows = rcur.fetchall()
    rcur.close()
    rconn.close()

    if not rows:
        print("  No multi-platform same-text clusters found.", flush=True)
        return

    now_utc = datetime.now(timezone.utc)
    stories: dict[str, tuple] = {}
    post_links: dict[tuple[str, str], tuple] = {}
    for r in rows:
        sid = r[0]
        if sid not in stories:
            stories[sid] = (
                sid, r[5], r[6], float(r[7] or 0.0), int(r[2]), int(r[3]), int(r[4]),
                int(r[10] or 0), int(r[9] or 0), json.dumps(list(r[8])), (r[1] or "")[:500], now_utc,
            )
        p_uid = _sha1_uid(r[11], r[12])
        post_links[(sid, p_uid)] = (sid, p_uid, r[11], r[13])

    wconn = get_pg_connection(read_only=False)
    wcur = wconn.cursor()
    psycopg2.extras.execute_values(
        wcur,
        """INSERT INTO cross_platform_stories (
               story_id, origin_platform, origin_time, spread_duration_hours,
               n_platforms, n_posts, n_unique_posts, observed_views, total_engagement,
               platforms, snippet, created_at
           ) VALUES %s
           ON CONFLICT (story_id) DO UPDATE SET
               origin_platform = EXCLUDED.origin_platform, origin_time = EXCLUDED.origin_time,
               spread_duration_hours = EXCLUDED.spread_duration_hours, n_platforms = EXCLUDED.n_platforms,
               n_posts = EXCLUDED.n_posts, n_unique_posts = EXCLUDED.n_unique_posts,
               observed_views = EXCLUDED.observed_views, total_engagement = EXCLUDED.total_engagement,
               platforms = EXCLUDED.platforms, snippet = EXCLUDED.snippet, created_at = NOW();""",
        list(stories.values()),
        page_size=500,
    )
    psycopg2.extras.execute_values(
        wcur,
        """INSERT INTO cross_platform_posts (story_id, post_uid, platform, posted_at)
           VALUES %s ON CONFLICT (story_id, post_uid) DO NOTHING;""",
        list(post_links.values()),
        page_size=2000,
    )
    wconn.commit()
    wcur.close()
    wconn.close()
    print(f"  -> Upserted {len(stories):,} stories and {len(post_links):,} post links in {time.time() - t0:.1f}s.", flush=True)


def run_tier2_shared_links(limit_links: int = 300, recent_days: int | None = None):
    """Tier 2: Shared article URLs across 2+ platforms -> cross_platform_url_links + cross_platform_url_posts."""
    print("\n=== Tier 2: Cross-Platform Shared URL Links (-> PostgreSQL) ===", flush=True)
    t0 = time.time()
    rconn = get_pg_connection(read_only=True)
    rcur = rconn.cursor()

    date_filter = f"AND posted_at >= NOW() - INTERVAL '{int(recent_days)} days'" if recent_days else ""
    rcur.execute(f"""
        WITH base_posts AS ({BASE_POSTS_SQL})
        SELECT platform, native_id, text, posted_at, engagement, views
        FROM base_posts
        WHERE posted_at IS NOT NULL AND native_id IS NOT NULL
          AND text LIKE '%http%' {date_filter};
    """)
    rows = rcur.fetchall()
    rcur.close()
    rconn.close()

    by_url: dict[str, list[dict]] = defaultdict(list)
    for plat, nid, txt, posted_at, eng, views in rows:
        urls = set(URL_RE.findall(txt or ""))
        for u in urls:
            key, host, path = _normalise_url(u)
            if not key or not host or host in URL_DENY_HOSTS:
                continue
            is_short = host in URL_SHORTENERS
            if not is_short and len(path or "") < URL_MIN_PATH:
                continue
            by_url[key].append({
                "post_uid": _sha1_uid(plat, nid),
                "platform": plat,
                "posted_at": posted_at,
                "engagement": int(eng or 0),
                "views": int(views or 0),
                "host": host,
                "is_short": is_short,
            })

    now_utc = datetime.now(timezone.utc)
    link_tuples = []
    post_tuples = []
    for key, items in by_url.items():
        plats = sorted({x["platform"] for x in items})
        if len(plats) < 2:
            continue
        items.sort(key=lambda x: x["posted_at"])
        t_min, t_max = items[0]["posted_at"], items[-1]["posted_at"]
        spread_h = round(max(0.0, (t_max - t_min).total_seconds() / 3600.0), 1)
        is_short = items[0]["is_short"]
        if is_short:
            conf = "medium"
        elif spread_h > URL_MAX_SPREAD_DAYS * 24.0:
            conf = "low"
        else:
            conf = "high"

        uniq_posts = {x["post_uid"]: x for x in items}
        link_id = hashlib.md5(key.encode("utf-8")).hexdigest()
        obs_views = sum(x["views"] for x in uniq_posts.values())
        tot_eng = sum(x["engagement"] for x in uniq_posts.values())
        link_tuples.append((
            link_id, "https://" + key, items[0]["host"][:255], conf,
            len(plats), len(items), len(uniq_posts), len(uniq_posts),
            plats, items[0]["platform"], 0.0, t_min, spread_h, obs_views, min(tot_eng, 2_000_000_000), now_utc,
        ))
        for x in uniq_posts.values():
            post_tuples.append((link_id, x["post_uid"], x["platform"], x["posted_at"]))

    link_tuples.sort(key=lambda x: (x[4], x[13], x[14], x[5]), reverse=True)
    link_tuples = link_tuples[:limit_links]
    keep_ids = {x[0] for x in link_tuples}
    post_tuples = [p for p in post_tuples if p[0] in keep_ids]

    if not link_tuples:
        print("  No multi-platform shared URLs found.", flush=True)
        return

    wconn = get_pg_connection(read_only=False)
    wcur = wconn.cursor()
    psycopg2.extras.execute_values(
        wcur,
        """INSERT INTO cross_platform_url_links (
               link_id, url, host, match_confidence, n_platforms, n_posts, n_unique_posts,
               n_authors, platforms, origin_platform, origin_scrape_lag_days, origin_time,
               spread_duration_hours, observed_views, total_engagement, created_at
           ) VALUES %s
           ON CONFLICT (link_id) DO UPDATE SET
               match_confidence = EXCLUDED.match_confidence, n_platforms = EXCLUDED.n_platforms,
               n_posts = EXCLUDED.n_posts, n_unique_posts = EXCLUDED.n_unique_posts,
               platforms = EXCLUDED.platforms, origin_platform = EXCLUDED.origin_platform,
               origin_time = EXCLUDED.origin_time, spread_duration_hours = EXCLUDED.spread_duration_hours,
               observed_views = EXCLUDED.observed_views, total_engagement = EXCLUDED.total_engagement,
               created_at = NOW();""",
        link_tuples,
        page_size=500,
    )
    psycopg2.extras.execute_values(
        wcur,
        """INSERT INTO cross_platform_url_posts (link_id, post_uid, platform, posted_at)
           VALUES %s ON CONFLICT (link_id, post_uid) DO NOTHING;""",
        post_tuples,
        page_size=2000,
    )
    wconn.commit()
    wcur.close()
    wconn.close()
    print(f"  -> Upserted {len(link_tuples):,} shared URL links and {len(post_tuples):,} post links in {time.time() - t0:.1f}s.", flush=True)


def run_tier3_semantic_events(recent_days: int = 14, max_posts_per_plat: int = 3000):
    """Tier 3: Cross-platform BGE-M3 embedding similarity >= 0.85 within 3 days -> cross_platform_semantic_events + posts."""
    print(f"\n=== Tier 3: Cross-Platform Semantic Events (last {recent_days}d, cosine >= {SEM_SIM_THRESHOLD} -> PostgreSQL) ===", flush=True)
    t0 = time.time()
    rconn = get_pg_connection(read_only=True)
    rcur = rconn.cursor()

    emb_sources = [
        ("twitter", "SELECT 'twitter', COALESCE(tweet_id::text, id::text), COALESCE(translated_text, text), posted_at, embedding::text FROM twitter_posts WHERE embedding IS NOT NULL AND posted_at >= NOW() - INTERVAL %s AND LENGTH(TRIM(COALESCE(translated_text, text, ''))) >= 35 ORDER BY posted_at DESC LIMIT %s"),
        ("telegram", "SELECT 'telegram', COALESCE(message_id::text, id::text), COALESCE(translated_text, text), posted_at, embedding::text FROM telegram_posts WHERE embedding IS NOT NULL AND posted_at >= NOW() - INTERVAL %s AND LENGTH(TRIM(COALESCE(translated_text, text, ''))) >= 35 ORDER BY posted_at DESC LIMIT %s"),
        ("reddit", "SELECT 'reddit', id::text, COALESCE(translated_text, text, body, title), posted_at, embedding::text FROM reddit_posts WHERE embedding IS NOT NULL AND posted_at >= NOW() - INTERVAL %s AND LENGTH(TRIM(COALESCE(translated_text, text, body, title, ''))) >= 35 ORDER BY posted_at DESC LIMIT %s"),
        ("youtube_video", "SELECT 'youtube_video', video_id, COALESCE(video_title, '') || E'\\n' || COALESCE(video_description, ''), video_published_at, embedding::text FROM youtube_videos WHERE embedding IS NOT NULL AND video_published_at >= NOW() - INTERVAL %s ORDER BY video_published_at DESC LIMIT %s"),
        ("tiktok", "SELECT 'tiktok', post_id::text, COALESCE(translated_desc, \"desc\"), to_timestamp(create_time), embedding::text FROM tiktok_posts WHERE embedding IS NOT NULL AND create_time > 0 AND to_timestamp(create_time) >= NOW() - INTERVAL %s AND LENGTH(TRIM(COALESCE(translated_desc, \"desc\", ''))) >= 35 ORDER BY create_time DESC LIMIT %s"),
    ]

    meta = []
    vecs = []
    interval_str = f"{int(recent_days)} days"
    for plat, sql in emb_sources:
        try:
            rcur.execute(sql, (interval_str, max_posts_per_plat))
            for r in rcur.fetchall():
                if not r[4]:
                    continue
                arr = np.fromstring(r[4].strip("[]"), sep=",", dtype=np.float32)
                norm = float(np.linalg.norm(arr))
                if arr.size < 32 or norm <= 0:
                    continue
                vecs.append(arr / norm)
                meta.append({
                    "post_uid": _sha1_uid(r[0], r[1]),
                    "platform": r[0],
                    "text": (r[2] or "").strip(),
                    "posted_at": r[3],
                })
        except Exception as e:
            rconn.rollback()
            print(f"  [semantic] skipped {plat}: {e}", flush=True)

    rcur.close()
    rconn.close()

    if len(meta) < 2:
        print("  Not enough embedded posts in window for semantic matching.", flush=True)
        return

    mat = np.vstack(vecs)
    n = len(meta)
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    edge_sims: dict[int, list[float]] = defaultdict(list)
    times = [m["posted_at"].timestamp() for m in meta]
    plats = [m["platform"] for m in meta]
    texts_low = [re.sub(r"\s+", " ", m["text"].lower())[:180] for m in meta]
    max_sec = SEM_MAX_DAYS * 86400.0

    # Block matrix multiply to stay memory-safe
    block = 1024
    for i0 in range(0, n, block):
        i1 = min(n, i0 + block)
        sims = mat[i0:i1] @ mat.T
        rows_i, cols_j = np.where(sims >= SEM_SIM_THRESHOLD)
        for ri, cj in zip(rows_i, cols_j):
            gi = i0 + int(ri)
            gj = int(cj)
            if gj <= gi or plats[gi] == plats[gj]:
                continue
            if abs(times[gi] - times[gj]) > max_sec:
                continue
            if texts_low[gi] == texts_low[gj]:
                continue
            ra, rb = find(gi), find(gj)
            if ra != rb:
                parent[rb] = ra
            edge_sims[ra].append(float(sims[ri, cj]))

    comps: dict[int, list[int]] = defaultdict(list)
    for idx in range(n):
        comps[find(idx)].append(idx)

    now_utc = datetime.now(timezone.utc)
    event_tuples = []
    post_tuples = []
    for root_id, members in comps.items():
        if len(members) < 2:
            continue
        m_plats = sorted({meta[i]["platform"] for i in members})
        if len(m_plats) < 2:
            continue
        members.sort(key=lambda i: meta[i]["posted_at"])
        first = meta[members[0]]
        last = meta[members[-1]]
        spread_h = round(max(0.0, (last["posted_at"] - first["posted_at"]).total_seconds() / 3600.0), 1)
        uids_sorted = sorted({meta[i]["post_uid"] for i in members})
        ev_id = hashlib.md5("|".join(uids_sorted[:10]).encode("utf-8")).hexdigest()
        sims_list = edge_sims.get(root_id) or [SEM_SIM_THRESHOLD]
        avg_conf = round(float(np.mean(sims_list)), 4)

        event_tuples.append((
            ev_id, first["text"][:500], len(m_plats), len(uids_sorted),
            first["platform"], first["posted_at"], spread_h, avg_conf, now_utc,
        ))
        for i in members:
            post_tuples.append((ev_id, meta[i]["post_uid"], meta[i]["platform"], meta[i]["posted_at"]))

    if not event_tuples:
        print("  No new multi-platform semantic events found in window.", flush=True)
        return

    wconn = get_pg_connection(read_only=False)
    wcur = wconn.cursor()
    psycopg2.extras.execute_values(
        wcur,
        """INSERT INTO cross_platform_semantic_events (
               event_id, snippet, n_platforms, n_posts, origin_platform,
               origin_time, spread_duration_hours, match_confidence, created_at
           ) VALUES %s
           ON CONFLICT (event_id) DO UPDATE SET
               n_platforms = EXCLUDED.n_platforms, n_posts = EXCLUDED.n_posts,
               spread_duration_hours = EXCLUDED.spread_duration_hours,
               match_confidence = EXCLUDED.match_confidence, created_at = NOW();""",
        event_tuples,
        page_size=500,
    )
    psycopg2.extras.execute_values(
        wcur,
        """INSERT INTO cross_platform_semantic_posts (event_id, post_uid, platform, posted_at)
           VALUES %s ON CONFLICT (event_id, post_uid) DO NOTHING;""",
        post_tuples,
        page_size=2000,
    )
    wconn.commit()
    wcur.close()
    wconn.close()
    print(f"  -> Upserted {len(event_tuples):,} semantic events and {len(post_tuples):,} post links in {time.time() - t0:.1f}s.", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Direct PostgreSQL Cross-Platform Pipeline (All 3 Tiers, Zero DuckDB)")
    parser.add_argument("--stories", action="store_true", help="Run Tier 1: Same-text stories")
    parser.add_argument("--links", action="store_true", help="Run Tier 2: Shared URL links")
    parser.add_argument("--semantic", action="store_true", help="Run Tier 3: Semantic embedding events")
    parser.add_argument("--all", action="store_true", help="Run all 3 tiers")
    parser.add_argument("--limit", type=int, default=250, help="Max stories / links to upsert")
    parser.add_argument("--recent-days", type=int, default=14, help="Lookback window for URL/semantic matching")
    parser.add_argument("--semantic-max", type=int, default=2000, help="Max embedded posts per platform for Tier 3")
    args = parser.parse_args()

    run_all = args.all or not any([args.stories, args.links, args.semantic])
    if run_all or args.stories:
        run_tier1_same_text(limit_stories=args.limit)
    if run_all or args.links:
        run_tier2_shared_links(limit_links=args.limit, recent_days=args.recent_days)
    if run_all or args.semantic:
        run_tier3_semantic_events(recent_days=args.recent_days, max_posts_per_plat=args.semantic_max)

    print("\n[SUCCESS] Direct PostgreSQL cross-platform pipeline complete (zero DuckDB).", flush=True)
