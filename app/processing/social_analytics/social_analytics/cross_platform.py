"""
Cross-Platform Spread Detection Stage (Direct PostgreSQL -> cross_platform_*).

Detects stories/URLs/semantic events spreading across >= 2 distinct platforms
within a rolling window directly from PostgreSQL (no DuckDB/parquet required):
  1. Shared URL links -> ``cross_platform_url_links``, ``cross_platform_url_posts``
  2. Headline/text-fingerprint stories -> ``cross_platform_stories``, ``cross_platform_posts``
  3. Token/cosine semantic events -> ``cross_platform_semantic_events``, ``cross_platform_semantic_posts``
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urlparse, urlunparse, parse_qsl, urlencode

import psycopg2.extras
from sqlalchemy import text

from social_analytics.db import engine
from social_analytics.post_enrichment import PLATFORM_TABLE_SPECS, sha1_uid

logger = logging.getLogger(__name__)

_URL_RE = re.compile(r"https?://[^\s<>\"'\]\)]+", re.IGNORECASE)
_TOKEN_RE = re.compile(r"[a-zA-Z0-9]{3,}")
_TRACKING_PARAMS = frozenset({
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "fbclid", "gclid", "igshid", "ref", "ref_src", "s", "t", "si", "feature",
})
_IGNORED_HOSTS = frozenset({
    "t.co", "bit.ly", "tinyurl.com", "goo.gl", "ow.ly", "buff.ly",
    "twitter.com", "x.com", "instagram.com", "facebook.com", "fb.watch",
    "youtube.com", "youtu.be", "t.me", "reddit.com", "linkedin.com", "tiktok.com",
})
_STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
    "have", "has", "had", "not", "but", "you", "your", "our", "their", "they",
    "will", "would", "could", "should", "about", "into", "over", "after", "more",
    "http", "https", "www", "com", "org", "net", "amp", "via", "new", "news",
})


def _normalize_url(raw_url: str) -> Optional[Tuple[str, str]]:
    try:
        u = raw_url.rstrip(".,;:!?)")
        parsed = urlparse(u)
        host = (parsed.netloc or "").lower().lstrip("www.")
        if not host or host in _IGNORED_HOSTS or "." not in host:
            return None
        qs = [(k, v) for k, v in parse_qsl(parsed.query) if k.lower() not in _TRACKING_PARAMS]
        path = parsed.path.rstrip("/") or "/"
        if path == "/" and not qs:
            return None
        clean = urlunparse(("https", host, path, "", urlencode(qs), ""))
        return clean, host
    except Exception:
        return None


def _text_tokens(s: str) -> List[str]:
    clean = _URL_RE.sub(" ", s or "").lower()
    return [t for t in _TOKEN_RE.findall(clean) if t not in _STOPWORDS]


def _story_fingerprint(tokens: List[str]) -> Optional[str]:
    if len(tokens) < 6:
        return None
    # Deterministic sorted top-8 distinctive tokens (len >= 4)
    distinct = sorted({t for t in tokens if len(t) >= 4})[:8]
    if len(distinct) < 4:
        return None
    return hashlib.sha1(" ".join(distinct).encode()).hexdigest()[:16]


def run_cross_platform_detection(lookback_days: int = 30, limit_per_table: int = 4000) -> Dict[str, Any]:
    """Scan recent posts across platforms and upsert URL links, stories & semantic events."""
    t0 = time.time()
    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days)
    now_utc = datetime.now(timezone.utc)

    posts: List[Dict[str, Any]] = []
    with engine.connect() as conn:
        schema_rows = conn.execute(
            text("SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = 'public'")
        ).fetchall()
        schema_cols: Dict[str, Set[str]] = defaultdict(set)
        for tbl, col in schema_rows:
            schema_cols[tbl].add(col)

        for spec in PLATFORM_TABLE_SPECS:
            table = spec["table"]
            plat = spec["platform"]
            cols = schema_cols.get(table)
            if not cols or spec["id"] not in cols or spec["time"] not in cols:
                continue
            avail_text = [c for c in spec["text"] if c in cols]
            if not avail_text:
                continue
            text_expr = "COALESCE(" + ", ".join(f'NULLIF(CAST("{c}" AS text), \'\')' for c in avail_text) + ", '')"
            avail_eng = [c for c in spec["eng"] if c in cols]
            eng_expr = " + ".join(f'COALESCE(CAST("{c}" AS bigint), 0)' for c in avail_eng) if avail_eng else "0::bigint"

            rows = conn.execute(
                text(
                    f"""
                    SELECT
                        CAST("{spec['id']}" AS text) AS native_id,
                        CAST("{spec['time']}" AS timestamptz) AS posted_at,
                        {text_expr} AS body_text,
                        ({eng_expr}) AS eng
                    FROM public."{table}"
                    WHERE "{spec['time']}" >= :cutoff
                      AND "{spec['time']}" <= NOW()
                    ORDER BY "{spec['time']}" DESC
                    LIMIT :lim
                    """
                ),
                {"cutoff": cutoff, "lim": limit_per_table},
            ).fetchall()

            for nid, pat, body, eng in rows:
                if not body or len(body.strip()) < 25:
                    continue
                if pat and pat.tzinfo is None:
                    pat = pat.replace(tzinfo=timezone.utc)
                posts.append({
                    "post_uid": sha1_uid(plat, nid),
                    "platform": plat,
                    "posted_at": pat or now_utc,
                    "text": body.strip(),
                    "eng": int(eng or 0),
                })

    if not posts:
        return {"rows_affected": 0, "url_links": 0, "stories": 0, "semantic_events": 0, "duration_sec": round(time.time() - t0, 2)}

    # 1. Shared URL links across >= 2 platforms
    url_groups: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    url_hosts: Dict[str, str] = {}
    for p in posts:
        seen_urls: Set[str] = set()
        for raw_u in _URL_RE.findall(p["text"]):
            norm = _normalize_url(raw_u)
            if norm and norm[0] not in seen_urls:
                seen_urls.add(norm[0])
                url_groups[norm[0]].append(p)
                url_hosts[norm[0]] = norm[1]

    url_link_rows: List[tuple] = []
    url_post_rows: List[tuple] = []
    for clean_url, grp in url_groups.items():
        plats = sorted({x["platform"] for x in grp})
        if len(plats) < 2:
            continue
        grp_sorted = sorted(grp, key=lambda x: x["posted_at"])
        origin = grp_sorted[0]
        spread_hrs = round((grp_sorted[-1]["posted_at"] - origin["posted_at"]).total_seconds() / 3600.0, 2)
        lid = "url_" + hashlib.sha1(clean_url.encode()).hexdigest()[:16]
        total_eng = int(sum(x["eng"] for x in grp))
        url_link_rows.append((
            lid, clean_url, url_hosts[clean_url], "high",
            len(plats), len(grp), len({x["post_uid"] for x in grp}), len(grp),
            plats, origin["platform"], 0.0, origin["posted_at"],
            spread_hrs, 0, total_eng, now_utc,
        ))
        for x in grp:
            url_post_rows.append((lid, x["post_uid"], x["platform"], x["posted_at"]))

    # 2. Story fingerprint groups across >= 2 platforms
    fp_groups: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for p in posts:
        toks = _text_tokens(p["text"])
        p["_tokens"] = set(toks)
        fp = _story_fingerprint(toks)
        if fp:
            fp_groups[fp].append(p)

    story_rows: List[tuple] = []
    story_post_rows: List[tuple] = []
    for fp, grp in fp_groups.items():
        plats = sorted({x["platform"] for x in grp})
        if len(plats) < 2:
            continue
        grp_sorted = sorted(grp, key=lambda x: x["posted_at"])
        origin = grp_sorted[0]
        spread_hrs = round((grp_sorted[-1]["posted_at"] - origin["posted_at"]).total_seconds() / 3600.0, 2)
        sid = "story_" + fp
        snippet = origin["text"][:280].replace("\n", " ")
        total_eng = int(sum(x["eng"] for x in grp))
        story_rows.append((
            sid, snippet, len(plats), len(grp), len({x["post_uid"] for x in grp}),
            origin["platform"], origin["posted_at"], spread_hrs,
            json.dumps(plats), total_eng, 0, now_utc,
        ))
        for x in grp:
            story_post_rows.append((sid, x["post_uid"], x["platform"], x["posted_at"]))

    # 3. Semantic events (inverted-index token Jaccard >= 0.45 across >= 2 platforms within 72h)
    inv_index: Dict[str, List[int]] = defaultdict(list)
    for idx, p in enumerate(posts):
        for tok in list(p["_tokens"])[:12]:
            if len(tok) >= 5:
                inv_index[tok].append(idx)

    visited: Set[int] = set()
    sem_event_rows: List[tuple] = []
    sem_post_rows: List[tuple] = []
    for idx, p in enumerate(posts):
        if idx in visited or len(p["_tokens"]) < 6:
            continue
        cand_counts: Dict[int, int] = defaultdict(int)
        for tok in list(p["_tokens"])[:12]:
            if len(tok) >= 5 and len(inv_index[tok]) <= 200:
                for c_idx in inv_index[tok]:
                    if c_idx > idx and c_idx not in visited:
                        cand_counts[c_idx] += 1
        cluster = [p]
        cluster_idxs = [idx]
        for c_idx, overlap in cand_counts.items():
            if overlap < 4:
                continue
            cand = posts[c_idx]
            if abs((cand["posted_at"] - p["posted_at"]).total_seconds()) > 72 * 3600:
                continue
            union_sz = len(p["_tokens"] | cand["_tokens"])
            if union_sz > 0 and (len(p["_tokens"] & cand["_tokens"]) / union_sz) >= 0.45:
                cluster.append(cand)
                cluster_idxs.append(c_idx)
        plats = sorted({x["platform"] for x in cluster})
        if len(plats) >= 2:
            for ci in cluster_idxs:
                visited.add(ci)
            c_sorted = sorted(cluster, key=lambda x: x["posted_at"])
            origin = c_sorted[0]
            spread_hrs = round((c_sorted[-1]["posted_at"] - origin["posted_at"]).total_seconds() / 3600.0, 2)
            eid = "sem_" + hashlib.sha1(f"{origin['post_uid']}:{len(cluster)}".encode()).hexdigest()[:16]
            sem_event_rows.append((
                eid, origin["text"][:280].replace("\n", " "),
                len(plats), len(cluster), origin["platform"], origin["posted_at"],
                spread_hrs, 0.78, now_utc,
            ))
            for x in cluster:
                sem_post_rows.append((eid, x["post_uid"], x["platform"], x["posted_at"]))

    with engine.begin() as conn:
        raw_conn = conn.connection
        with raw_conn.cursor() as cur:
            if url_link_rows:
                psycopg2.extras.execute_values(
                    cur,
                    """
                    INSERT INTO public.cross_platform_url_links (
                        link_id, url, host, match_confidence, n_platforms, n_posts, n_unique_posts,
                        n_authors, platforms, origin_platform, origin_scrape_lag_days, origin_time,
                        spread_duration_hours, observed_views, total_engagement, created_at
                    ) VALUES %s
                    ON CONFLICT (link_id) DO UPDATE SET
                        n_platforms = EXCLUDED.n_platforms,
                        n_posts = EXCLUDED.n_posts,
                        platforms = EXCLUDED.platforms,
                        spread_duration_hours = EXCLUDED.spread_duration_hours,
                        total_engagement = EXCLUDED.total_engagement
                    """,
                    url_link_rows,
                    page_size=500,
                )
            if url_post_rows:
                psycopg2.extras.execute_values(
                    cur,
                    "INSERT INTO public.cross_platform_url_posts (link_id, post_uid, platform, posted_at) VALUES %s ON CONFLICT DO NOTHING",
                    url_post_rows,
                    page_size=1000,
                )
            if story_rows:
                psycopg2.extras.execute_values(
                    cur,
                    """
                    INSERT INTO public.cross_platform_stories (
                        story_id, snippet, n_platforms, n_posts, n_unique_posts,
                        origin_platform, origin_time, spread_duration_hours,
                        platforms, total_engagement, observed_views, created_at
                    ) VALUES %s
                    ON CONFLICT (story_id) DO UPDATE SET
                        n_platforms = EXCLUDED.n_platforms,
                        n_posts = EXCLUDED.n_posts,
                        platforms = EXCLUDED.platforms,
                        spread_duration_hours = EXCLUDED.spread_duration_hours,
                        total_engagement = EXCLUDED.total_engagement
                    """,
                    story_rows,
                    page_size=500,
                )
            if story_post_rows:
                psycopg2.extras.execute_values(
                    cur,
                    "INSERT INTO public.cross_platform_posts (story_id, post_uid, platform, posted_at) VALUES %s ON CONFLICT DO NOTHING",
                    story_post_rows,
                    page_size=1000,
                )
            if sem_event_rows:
                psycopg2.extras.execute_values(
                    cur,
                    """
                    INSERT INTO public.cross_platform_semantic_events (
                        event_id, snippet, n_platforms, n_posts,
                        origin_platform, origin_time, spread_duration_hours,
                        match_confidence, created_at
                    ) VALUES %s
                    ON CONFLICT (event_id) DO UPDATE SET
                        n_platforms = EXCLUDED.n_platforms,
                        n_posts = EXCLUDED.n_posts,
                        spread_duration_hours = EXCLUDED.spread_duration_hours
                    """,
                    sem_event_rows,
                    page_size=500,
                )
            if sem_post_rows:
                psycopg2.extras.execute_values(
                    cur,
                    "INSERT INTO public.cross_platform_semantic_posts (event_id, post_uid, platform, posted_at) VALUES %s ON CONFLICT DO NOTHING",
                    sem_post_rows,
                    page_size=1000,
                )

    elapsed = round(time.time() - t0, 2)
    logger.info(
        "cross_platform completed: %d url links, %d stories, %d semantic events in %.2fs",
        len(url_link_rows), len(story_rows), len(sem_event_rows), elapsed,
    )
    return {
        "rows_affected": len(url_link_rows) + len(story_rows) + len(sem_event_rows),
        "url_links": len(url_link_rows),
        "stories": len(story_rows),
        "semantic_events": len(sem_event_rows),
        "duration_sec": elapsed,
    }
