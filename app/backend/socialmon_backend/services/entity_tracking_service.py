"""
Entity Tracking Service:
Extracts, aggregates, and serves entity intelligence (PERSON/POI, LOCATION/LOI, ORGANIZATION/OOI, EVENT/EOI)
across all 23 monitored social media platforms.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional
from sqlalchemy import text
from socialmon_backend.database import engine
from socialmon_backend.platform_config import PLATFORM_GROUPS, PLATFORMS

logger = logging.getLogger(__name__)


_ET_PLATFORM_ALIASES: Dict[str, List[str]] = {
    "twitter": ["twitter_posts", "x_posts", "twitter", "twitter_x"],
    "baidu": ["baidu_images", "baidu_tieba_posts", "baidu_video_posts", "baidu_image", "baidu_tieba", "baidu_video", "baidu"],
    "youtube": ["youtube_videos", "youtube_comments", "youtube_video", "youtube"],
    "facebook": ["facebook_posts", "facebook_profile_posts", "facebook", "facebook_profile"],
    "element": ["kashmirfight_posts", "element_messages", "kashmirfight", "element"],
    "rocketchat": ["rocketchat_messages", "rocketchat", "rocket-chat"],
    "wechat": ["wechat_posts", "wechat"],
}


def _expand_et_platforms(platforms: Optional[List[str]]) -> Optional[List[str]]:
    """Expand logical platform keys into entity_tracking_summary platform/table keys."""
    if not platforms:
        return None
    group_map = {g["key"]: g["tables"] for g in PLATFORM_GROUPS}
    expanded: List[str] = []
    seen = set()
    for p in platforms:
        key = (p or "").strip().lower()
        if not key:
            continue
        candidates = [key, f"{key}_posts", *group_map.get(key, []), *_ET_PLATFORM_ALIASES.get(key, [])]
        for c in candidates:
            if c not in seen:
                seen.add(c)
                expanded.append(c)
    return expanded or None

# Complete Taxonomy definition requested by user
ENTITY_TAXONOMY = {
    "PERSON": {
        "label": "Person (POI)",
        "icon": "👤",
        "description": "Persons of Interest, leaders, military commanders, and analysts",
        "subcategories": {
            "political_leader": "Political Leader / Head of State",
            "civilian": "Civilian / Public Figure",
            "military_personnel": "Military Commander / Officer",
            "journalist_analyst": "Journalist / Defense Analyst",
            "legal_actor": "Judicial / Legal Official",
        }
    },
    "LOCATION": {
        "label": "Location (LOI)",
        "icon": "📍",
        "description": "Locations of Interest, conflict zones, bases, corridors, and disputed borders",
        "subcategories": {
            "country": "Sovereign State / Nation",
            "geographic_location": "Geographic Location / City / Province",
            "conflict_zone": "Active Conflict Zone / Hostile Sector",
            "disputed_border": "Disputed Border / Line of Actual Control",
            "military_installation": "Military Installation / Airbase / Garrison",
            "naval_base_port": "Naval Base / Strategic Port Facility",
            "strategic_corridor": "Strategic Transit Corridor / Choke Point",
            "restricted_operational_zone": "Restricted Operational Zone",
            "territorial_waters": "Territorial Waters / Maritime EEZ",
            "refugee_camp_displacement_zone": "Displacement / Humanitarian Zone",
        }
    },
    "ORGANIZATION": {
        "label": "Organization (OOI)",
        "icon": "🏢",
        "description": "Organizations of Interest, military branches, hardware, and non-state groups",
        "subcategories": {
            "government_body": "Government Body / Executive Agency",
            "political_party": "Political Party / Coalition",
            "commercial_company": "Commercial Corporation / Defense Contractor",
            "military_branch_coalition": "Armed Forces Branch / Military Coalition",
            "militant_group_non_state": "Militant / Insurgent Group",
            "ngo": "Non-Governmental Organization / Agency",
            "military_hardware": "Military Weapon System / Hardware",
            "naval_vessel": "Naval Warship / Combatant Vessel",
        }
    },
    "EVENT": {
        "label": "Event / Incident (EOI)",
        "icon": "⚡",
        "description": "Events of Interest, military maneuvers, and protests",
        "subcategories": {
            "military_exercise": "Joint Military Exercise / Maneuver",
            "protest_demonstration": "Protest / Mass Demonstration",
        }
    }
}

# Fast lookup from subcategory to category and human label
SUBCAT_TO_CAT: Dict[str, str] = {}
SUBCAT_LABELS: Dict[str, str] = {}
for cat_key, cat_data in ENTITY_TAXONOMY.items():
    for sub_key, sub_label in cat_data["subcategories"].items():
        SUBCAT_TO_CAT[sub_key] = cat_key
        SUBCAT_LABELS[sub_key] = sub_label

import time

# Simple thread-safe in-memory cache for ultra-fast tab response
_OVERVIEW_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
CACHE_TTL_SECONDS = 300  # 5 minutes


def _cache_key(from_date: Optional[str], to_date: Optional[str], platforms: Optional[List[str]], limit: int) -> str:
    plat_str = ",".join(sorted(platforms)) if platforms else "all"
    return f"{from_date or ''}_{to_date or ''}_{plat_str}_{limit}"


def get_taxonomy() -> Dict[str, Any]:
    """Returns the full hierarchical taxonomy of entity categories and subcategories."""
    return {
        "categories": [
            {
                "key": cat_key,
                "label": cat_data["label"],
                "icon": cat_data["icon"],
                "description": cat_data["description"],
                "subcategories": [
                    {
                        "key": sub_key,
                        "label": sub_label,
                    }
                    for sub_key, sub_label in cat_data["subcategories"].items()
                ]
            }
            for cat_key, cat_data in ENTITY_TAXONOMY.items()
        ]
    }


_SUMMARY_COLS_CACHE: Optional[set] = None


def _get_summary_cols(conn) -> set:
    global _SUMMARY_COLS_CACHE
    if _SUMMARY_COLS_CACHE is None:
        rows = conn.execute(
            text("SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'entity_tracking_summary'")
        ).fetchall()
        _SUMMARY_COLS_CACHE = {r[0] for r in rows}
    return _SUMMARY_COLS_CACHE


def get_entity_overview(
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
    platforms: Optional[List[str]] = None,
    limit: int = 7,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """
    Returns top entities (by default 7) in each category:
    PERSON, LOCATION, ORGANIZATION, EVENT, dynamically filtered by date interval and platforms.
    """
    ck = _cache_key(from_date, to_date, platforms, limit)
    now = time.time()
    if not force_refresh and ck in _OVERVIEW_CACHE:
        cached_time, cached_data = _OVERVIEW_CACHE[ck]
        if now - cached_time < CACHE_TTL_SECONDS:
            return cached_data

    has_custom_filters = bool(from_date or to_date or (platforms and len(platforms) > 0))
    if not has_custom_filters:
        # Ultra-fast query using pre-indexed entity_aggregate_rollup (< 15ms)
        categories_result = {}
        total_tracked_mentions = 0
        total_unique_entities = 0

        with engine.begin() as conn:
            active_platforms = int(
                conn.execute(text("SELECT COUNT(DISTINCT platform) FROM entity_tracking_summary")).scalar() or 0
            )
            for cat_key in ["PERSON", "LOCATION", "ORGANIZATION", "EVENT"]:
                top_query = text("""
                    SELECT 
                        entity_name,
                        subcategory,
                        total_mentions,
                        confidence,
                        source_platforms,
                        is_verified,
                        verified_by,
                        verified_at
                    FROM entity_aggregate_rollup
                    WHERE category = :cat
                    ORDER BY total_mentions DESC, confidence DESC
                    LIMIT :limit
                """)
                top_rows = conn.execute(top_query, {"cat": cat_key, "limit": limit}).fetchall()

                count_query = text("""
                    SELECT 
                        COUNT(*) as unique_entities,
                        COALESCE(SUM(total_mentions), 0) as total_mentions
                    FROM entity_aggregate_rollup
                    WHERE category = :cat
                """)
                count_row = conn.execute(count_query, {"cat": cat_key}).fetchone()

                cat_entities = []
                for r in top_rows:
                    subcat_code = r[1]
                    cat_entities.append({
                        "name": r[0],
                        "subcategory": subcat_code,
                        "subcategory_label": SUBCAT_LABELS.get(subcat_code, subcat_code.replace("_", " ").title()) if subcat_code else "",
                        "mentions": int(r[2]),
                        "confidence": float(r[3]) if r[3] is not None else 0.0,
                        "confidence_pct": round((float(r[3]) if r[3] is not None else 0.0) * 100, 1),
                        "platforms": r[4] if r[4] else [],
                        "is_verified": bool(r[5]),
                        "verified_by": r[6],
                        "verified_at": str(r[7]) if r[7] else None,
                    })

                unique_count = int(count_row[0]) if count_row else 0
                mentions_count = int(count_row[1]) if count_row else 0
                total_unique_entities += unique_count
                total_tracked_mentions += mentions_count

                cat_info = ENTITY_TAXONOMY[cat_key]
                categories_result[cat_key] = {
                    "key": cat_key,
                    "label": cat_info["label"],
                    "icon": cat_info["icon"],
                    "description": cat_info["description"],
                    "unique_entities": unique_count,
                    "total_mentions": mentions_count,
                    "top_entities": cat_entities,
                }

        result = {
            "categories": categories_result,
            "total_unique_entities": total_unique_entities,
            "total_tracked_mentions": total_tracked_mentions,
            "active_platforms": active_platforms,
            "limit_applied": limit,
        }
        _OVERVIEW_CACHE[ck] = (time.time(), result)
        return result

    where_clauses = [
        "LENGTH(TRIM(entity_name)) >= 3",
        "avg_score >= 0.40",
    ]
    params: Dict[str, Any] = {}

    if from_date:
        where_clauses.append("post_date >= :from_date")
        params["from_date"] = from_date
    if to_date:
        where_clauses.append("post_date <= :to_date")
        params["to_date"] = to_date
    expanded_platforms = _expand_et_platforms(platforms)
    if expanded_platforms:
        where_clauses.append("platform = ANY(:platforms)")
        params["platforms"] = expanded_platforms

    categories_result = {}
    total_tracked_mentions = 0
    total_unique_entities = 0
    active_platforms = 0

    with engine.begin() as conn:
        scols = _get_summary_cols(conn)
        if "is_suppressed" in scols:
            where_clauses.append("COALESCE(is_suppressed, FALSE) = FALSE")
        where_sql = " AND ".join(where_clauses)
        ver_sel = (
            "BOOL_OR(COALESCE(is_verified, FALSE)) as is_verified, MAX(verified_by) as verified_by, MAX(verified_at) as verified_at"
            if {"is_verified", "verified_by", "verified_at"} <= scols
            else "FALSE as is_verified, NULL::text as verified_by, NULL::timestamptz as verified_at"
        )
        active_platforms = int(
            conn.execute(
                text(f"SELECT COUNT(DISTINCT platform) FROM entity_tracking_summary WHERE {where_sql}"),
                params,
            ).scalar() or 0
        )
        for cat_key in ["PERSON", "LOCATION", "ORGANIZATION", "EVENT"]:
            cat_where = f"{where_sql} AND category = :cat"
            cat_params = {**params, "cat": cat_key, "limit": limit}

            # Top entities in this category
            top_query = text(f"""
                SELECT 
                    entity_name,
                    subcategory,
                    SUM(mention_count) as total_mentions,
                    ROUND(AVG(avg_score)::numeric, 3) as confidence,
                    ARRAY_AGG(DISTINCT platform) as source_platforms,
                    {ver_sel}
                FROM entity_tracking_summary
                WHERE {cat_where}
                GROUP BY entity_name, subcategory
                ORDER BY total_mentions DESC, confidence DESC
                LIMIT :limit
            """)
            top_rows = conn.execute(top_query, cat_params).fetchall()

            # Category total counts
            count_query = text(f"""
                SELECT 
                    COUNT(DISTINCT entity_name) as unique_entities,
                    COALESCE(SUM(mention_count), 0) as total_mentions
                FROM entity_tracking_summary
                WHERE {cat_where}
            """)
            count_row = conn.execute(count_query, {**params, "cat": cat_key}).fetchone()

            cat_entities = []
            for r in top_rows:
                subcat_code = r[1]
                cat_entities.append({
                    "name": r[0],
                    "subcategory": subcat_code,
                    "subcategory_label": SUBCAT_LABELS.get(subcat_code, subcat_code.replace("_", " ").title()),
                    "mentions": int(r[2]),
                    "confidence": float(r[3]) if r[3] is not None else 0.0,
                    "confidence_pct": round((float(r[3]) if r[3] is not None else 0.0) * 100, 1),
                    "platforms": r[4] if r[4] else [],
                    "is_verified": bool(r[5]),
                    "verified_by": r[6],
                    "verified_at": str(r[7]) if r[7] else None,
                })

            unique_count = int(count_row[0]) if count_row else 0
            mentions_count = int(count_row[1]) if count_row else 0
            total_unique_entities += unique_count
            total_tracked_mentions += mentions_count

            cat_info = ENTITY_TAXONOMY[cat_key]
            categories_result[cat_key] = {
                "key": cat_key,
                "label": cat_info["label"],
                "icon": cat_info["icon"],
                "description": cat_info["description"],
                "unique_entities": unique_count,
                "total_mentions": mentions_count,
                "top_entities": cat_entities,
            }

    result = {
        "categories": categories_result,
        "total_unique_entities": total_unique_entities,
        "total_tracked_mentions": total_tracked_mentions,
        "active_platforms": active_platforms,
        "limit_applied": limit,
    }
    _OVERVIEW_CACHE[ck] = (time.time(), result)
    return result


def _build_multi_entity_search_clause(
    search: str,
    col_expr: str,
    params: Dict[str, Any],
    prefix: str = "esearch",
) -> Optional[str]:
    """
    Build a SQL OR-clause supporting searching by 2 or more entities separated by
    commas, semicolons, pipes, ampersands, slashes, plus signs, the word 'and',
    or spaces (while still matching multi-word phrases like 'operation sindoor').
    """
    raw = (search or "").strip()
    if not raw:
        return None

    # Split on explicit separators first: , ; | & / + or word "and"
    has_explicit_sep = bool(re.search(r"[,;|&/+]|\band\b", raw, flags=re.IGNORECASE))
    if has_explicit_sep:
        parts = re.split(r"(?:[,;|&/+]+|\band\b)", raw, flags=re.IGNORECASE)
        terms = [p.strip().lower() for p in parts if p and p.strip()]
    else:
        # Space-separated: include full phrase AND individual tokens (>= 2 chars)
        # so both "operation sindoor" and "trump modi" match seamlessly.
        tokens = [t.strip().lower() for t in re.split(r"[\s\-_]+", raw) if len(t.strip()) >= 2]
        full_phrase = raw.lower()
        terms = []
        if full_phrase:
            terms.append(full_phrase)
        for tok in tokens:
            if tok not in terms and tok not in ("and", "or", "the", "of"):
                terms.append(tok)

    # Deduplicate and cap to prevent huge SQL queries
    clean_terms: List[str] = []
    seen: set = set()
    for t in terms:
        if t and t not in seen:
            seen.add(t)
            clean_terms.append(t)
        if len(clean_terms) >= 15:
            break

    if not clean_terms:
        return None

    subclauses = []
    for idx, term in enumerate(clean_terms):
        pname = f"{prefix}_{idx}"
        subclauses.append(f"{col_expr} ILIKE :{pname}")
        params[pname] = f"%{term}%"

    return "(" + " OR ".join(subclauses) + ")"


def query_entities(
    category: Optional[str] = None,
    subcategory: Optional[str] = None,
    search: Optional[str] = None,
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
    platforms: Optional[List[str]] = None,
    page: int = 1,
    page_size: int = 50,
) -> Dict[str, Any]:
    """
    Search and filter all entities across categories, subcategories, platforms, and date range.
    Returns paginated entities with metadata.
    """
    has_custom_filters = bool(from_date or to_date or (platforms and len(platforms) > 0))
    if not has_custom_filters:
        # Ultra-fast query using pre-indexed entity_aggregate_rollup (< 15ms)
        rollup_where = []
        r_params: Dict[str, Any] = {}
        if category and category.upper() in ENTITY_TAXONOMY:
            rollup_where.append("category = :category")
            r_params["category"] = category.upper()
        if subcategory:
            rollup_where.append("subcategory = :subcategory")
            r_params["subcategory"] = subcategory.strip()
        if search and search.strip():
            s_clause = _build_multi_entity_search_clause(search, "entity_name", r_params, prefix="rsearch")
            if s_clause:
                rollup_where.append(s_clause)

        where_r_sql = ("WHERE " + " AND ".join(rollup_where)) if rollup_where else ""
        offset = max(0, (page - 1) * page_size)

        with engine.begin() as conn:
            count_sql = text(f"SELECT COUNT(*), COALESCE(SUM(total_mentions), 0) FROM entity_aggregate_rollup {where_r_sql}")
            c_row = conn.execute(count_sql, r_params).fetchone()
            total_items = int(c_row[0]) if c_row else 0
            total_mentions = int(c_row[1]) if c_row else 0

            query_sql = text(f"""
                SELECT 
                    entity_name,
                    category,
                    subcategory,
                    total_mentions,
                    confidence,
                    source_platforms,
                    is_verified,
                    verified_by,
                    verified_at
                FROM entity_aggregate_rollup
                {where_r_sql}
                ORDER BY total_mentions DESC, confidence DESC
                LIMIT :limit OFFSET :offset
            """)
            rows = conn.execute(query_sql, {**r_params, "limit": page_size, "offset": offset}).fetchall()

            items = []
            for r in rows:
                subcat = r[2]
                cat = r[1]
                items.append({
                    "name": r[0],
                    "category": cat,
                    "category_label": ENTITY_TAXONOMY.get(cat, {}).get("label", cat),
                    "subcategory": subcat,
                    "subcategory_label": SUBCAT_LABELS.get(subcat, subcat.replace("_", " ").title()) if subcat else "",
                    "mentions": int(r[3]),
                    "confidence": float(r[4]) if r[4] is not None else 0.0,
                    "confidence_pct": round((float(r[4]) if r[4] is not None else 0.0) * 100, 1),
                    "platforms": r[5] if r[5] else [],
                    "is_verified": bool(r[6]),
                    "verified_by": r[7],
                    "verified_at": str(r[8]) if r[8] else None,
                })

            total_pages = max(1, (total_items + page_size - 1) // page_size)
            return {
                "items": items,
                "total_items": total_items,
                "total_mentions": total_mentions,
                "page": page,
                "page_size": page_size,
                "total_pages": total_pages,
                "category": category,
                "subcategory": subcategory,
                "search": search,
            }

    where_clauses = [
        "LENGTH(TRIM(entity_name)) >= 3",
        "avg_score >= 0.40",
    ]
    params: Dict[str, Any] = {}

    if category and category.upper() in ENTITY_TAXONOMY:
        where_clauses.append("category = :category")
        params["category"] = category.upper()

    if subcategory:
        where_clauses.append("subcategory = :subcategory")
        params["subcategory"] = subcategory.strip()

    if search and search.strip():
        s_clause = _build_multi_entity_search_clause(search, "entity_name", params, prefix="qsearch")
        if s_clause:
            where_clauses.append(s_clause)

    if from_date:
        where_clauses.append("post_date >= :from_date")
        params["from_date"] = from_date

    if to_date:
        where_clauses.append("post_date <= :to_date")
        params["to_date"] = to_date

    expanded_platforms = _expand_et_platforms(platforms)
    if expanded_platforms:
        where_clauses.append("platform = ANY(:platforms)")
        params["platforms"] = expanded_platforms

    offset = max(0, (page - 1) * page_size)

    with engine.begin() as conn:
        scols = _get_summary_cols(conn)
        if "is_suppressed" in scols:
            where_clauses.append("COALESCE(is_suppressed, FALSE) = FALSE")
        where_sql = " AND ".join(where_clauses)
        ver_sel = (
            "BOOL_OR(COALESCE(is_verified, FALSE)) as is_verified, MAX(verified_by) as verified_by, MAX(verified_at) as verified_at"
            if {"is_verified", "verified_by", "verified_at"} <= scols
            else "FALSE as is_verified, NULL::text as verified_by, NULL::timestamptz as verified_at"
        )
        # Total count query
        count_sql = text(f"""
            SELECT 
                COUNT(DISTINCT (entity_name, subcategory)) as total_count,
                COALESCE(SUM(mention_count), 0) as total_mentions,
                COUNT(DISTINCT platform) as active_platforms
            FROM entity_tracking_summary
            WHERE {where_sql}
        """)
        c_row = conn.execute(count_sql, params).fetchone()
        total_items = int(c_row[0]) if c_row else 0
        total_mentions = int(c_row[1]) if c_row else 0
        active_platforms = int(c_row[2]) if c_row else 0

        # Items query
        query_sql = text(f"""
            SELECT 
                entity_name,
                category,
                subcategory,
                SUM(mention_count) as total_mentions,
                ROUND(AVG(avg_score)::numeric, 3) as confidence,
                ARRAY_AGG(DISTINCT platform) as source_platforms,
                {ver_sel}
            FROM entity_tracking_summary
            WHERE {where_sql}
            GROUP BY entity_name, category, subcategory
            ORDER BY total_mentions DESC, confidence DESC
            LIMIT :limit OFFSET :offset
        """)
        rows = conn.execute(query_sql, {**params, "limit": page_size, "offset": offset}).fetchall()

        items = []
        for r in rows:
            subcat = r[2]
            cat = r[1]
            items.append({
                "name": r[0],
                "category": cat,
                "category_label": ENTITY_TAXONOMY.get(cat, {}).get("label", cat),
                "subcategory": subcat,
                "subcategory_label": SUBCAT_LABELS.get(subcat, subcat.replace("_", " ").title()),
                "mentions": int(r[3]),
                "confidence": float(r[4]) if r[4] is not None else 0.0,
                "confidence_pct": round((float(r[4]) if r[4] is not None else 0.0) * 100, 1),
                "platforms": r[5] if r[5] else [],
                "is_verified": bool(r[6]),
                "verified_by": r[7],
                "verified_at": str(r[8]) if r[8] else None,
            })

    total_pages = max(1, (total_items + page_size - 1) // page_size)

    return {
        "items": items,
        "total": total_items,
        "total_mentions": total_mentions,
        "active_platforms": active_platforms,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
    }


def get_entity_posts(
    entity_name: str,
    platform: Optional[str] = None,
    limit: int = 15,
) -> Dict[str, Any]:
    """
    Fetches real sample posts containing the specified entity.
    """
    clean_name = entity_name.strip().lower()
    posts = []

    group_map = {g["key"]: g["tables"] for g in PLATFORM_GROUPS}
    if platform and platform in PLATFORMS:
        target_tables = [platform]
    elif platform and platform.lower() in group_map:
        target_tables = list(group_map[platform.lower()])
    else:
        target_tables = [
            "twitter_posts", "youtube_videos", "facebook_posts", "telegram_posts",
            "tiktok_posts", "reddit_posts", "wechat_posts",
        ]

    for tbl in target_tables:
        if tbl not in PLATFORMS:
            continue
        cfg = PLATFORMS[tbl]
        id_col = cfg.get("id_col", "id")
        time_col = cfg.get("time_col", "posted_at")
        text_cols = cfg.get("text_cols", ["text"])
        trans_cols = cfg.get("translated_cols", ["translated_text"])
        url_col = cfg.get("url_col")
        handle_col = cfg.get("handle_col")

        # Verify table and entity in isolated connection
        try:
            handle_expr = f'COALESCE("{handle_col}", \'unknown\')' if handle_col else "'unknown'"
            time_expr = f'"{time_col}"' if time_col else 'NULL'
            url_expr = f'"{url_col}"' if url_col else 'NULL'
            with engine.connect() as conn:
                sql = text(f"""
                    SELECT 
                        "{id_col}" as id,
                        COALESCE("{text_cols[0]}", '') as orig_text,
                        COALESCE("{trans_cols[0]}", '') as trans_text,
                        {handle_expr} as author,
                        {time_expr} as post_time,
                        {url_expr} as post_url
                    FROM "{tbl}",
                    LATERAL jsonb_array_elements(entities->'entities') as e
                    WHERE jsonb_typeof(entities->'entities') = 'array'
                      AND LOWER(TRIM(e->>'entity')) = :ename
                      AND (e->>'score')::float >= 0.40
                    ORDER BY 1 DESC
                    LIMIT :lim
                """)
                rows = conn.execute(sql, {"ename": clean_name, "lim": max(1, limit - len(posts))}).fetchall()
                for r in rows:
                    posts.append({
                        "id": str(r[0]),
                        "platform": tbl,
                        "platform_label": cfg.get("label", tbl),
                        "platform_icon": cfg.get("icon", "📱"),
                        "author": str(r[3]),
                        "text": str(r[1]),
                        "translated_text": str(r[2]),
                        "posted_at": str(r[4]) if r[4] else None,
                        "url": str(r[5]) if r[5] else None,
                    })
                if len(posts) >= limit:
                    break
        except Exception as e:
            logger.warning(f"Failed to fetch posts from {tbl}: {e}")

    return {
        "entity_name": clean_name,
        "posts": posts,
        "count": len(posts)
    }


# ==============================================================================
# RISK PROFILING (UN Rabat Threat Scoring — socialmon_backend.analytics_pipeline.risk_profiling)
# ==============================================================================

import re

def evaluate_single_post_threat(
    entity_name: str,
    text_content: str,
    author: str = "",
    category: str = "PERSON"
) -> Dict[str, Any]:
    """
    Evaluates threat to an entity grounded in UN Rabat Criteria & Threat Taxonomy.
    Guarantees:
    - Semantic Role Gating: differentiates TARGET vs SPEAKER vs SUBJECT.
    - Zero Dilution Overrules: R1 Direct Threat (min 80), R2 Doxxing (min 75), R3 News Gating (max 20).
    - If entity is SPEAKER or reported in news (SUBJECT), Threat-TO risk is strictly capped at LOW (<= 20).
    """
    clean_ent = entity_name.strip()
    ent_lower = clean_ent.lower()
    txt_lower = (text_content or "").lower()
    auth_lower = (author or "").lower()

    # 1. Detect if entity is the SPEAKER / AUTHOR
    speaker_patterns = [
        rf"\b{re.escape(ent_lower)}\s+(said|stated|condemned|warned|announced|expressed|urged|tweeted|posted|claimed|met|arrived|spoke|vowed|demanded)\b",
        rf"\b(statement|speech|press release|remarks|condemnation|announcement)\s+by\s+{re.escape(ent_lower)}\b",
        rf"\baccording to\s+{re.escape(ent_lower)}\b",
        rf"\b{re.escape(ent_lower)}'s\s+(office|spokesperson|ministry|statement|visit|speech)\b"
    ]
    is_speaker = (clean_ent and ent_lower in auth_lower) or any(re.search(p, txt_lower) for p in speaker_patterns)

    # 2. Detect if entity is the explicit TARGET of hostility or threats
    target_patterns = [
        rf"\b(kill|assassinate|attack|murder|hang|shoot|destroy|eliminate|bomb|strike|finish|behead|execute|lynch)\s+(off\s+)?{re.escape(ent_lower)}\b",
        rf"\b{re.escape(ent_lower)}\s+(will be killed|must die|will pay|should be eliminated|is a target|will not return|must be destroyed|facing death)\b",
        rf"\b(death to|down with|overthrow|hang)\s+{re.escape(ent_lower)}\b",
        rf"\b(attack|ambush|strike|target)\s+(on|against)\s+{re.escape(ent_lower)}\b",
        rf"\b(convoy|route|location|residence|house|flight)\s+of\s+{re.escape(ent_lower)}\s+(is\s+leaked|targeted|spotted|at)\b"
    ]
    is_target = any(re.search(p, txt_lower) for p in target_patterns)

    # 3. Detect operational doxxing / transit surveillance
    doxxing_patterns = [
        r"\b(convoy route|checkpoint at|landing at|flight schedule|transit route|current coordinates|gps coordinates)\b"
    ]
    is_doxxing = any(re.search(p, txt_lower) for p in doxxing_patterns) and ent_lower in txt_lower

    # 4. General conflict / violence cues in post
    violent_terms = ["kill", "murder", "bomb", "ied", "blast", "terrorist", "attack", "ambush", "strike", "assassinate"]
    has_violent_cues = any(w in txt_lower for w in violent_terms)

    # 5. Semantic Role & Threat Taxonomy assignment
    if is_target and any(w in txt_lower for w in ["kill", "assassinate", "bomb", "murder", "behead", "shoot"]):
        role = "TARGET"
        stance = "HOSTILE"
        threat_class = "T1_Direct"
        threat_name = "Direct Credible Violent Threat"
        intent, spec, imm, cap = 3, 3, 2, 2
        base = 48
    elif is_target or is_doxxing:
        role = "TARGET"
        stance = "HOSTILE"
        threat_class = "T3_Doxxing" if is_doxxing else "T2_Incite"
        threat_name = "Operational Doxxing / Reconnaissance" if is_doxxing else "Incitement to Violence & Disruption"
        intent, spec, imm, cap = 2, 3 if is_doxxing else 2, 2, 1
        base = 36 if is_doxxing else 40
    elif is_speaker:
        role = "SPEAKER"
        stance = "DEFENSIVE" if any(w in txt_lower for w in ["condemn", "peace", "warning", "justice"]) else "NEUTRAL"
        threat_class = "N0_Neutral"
        threat_name = "Official Statement / Quoted Speaker"
        intent, spec, imm, cap = 0, 0, 0, 0
        base = 0
    else:
        role = "SUBJECT"
        stance = "NEUTRAL"
        threat_class = "T8_General" if has_violent_cues else "N0_Neutral"
        threat_name = "General News & Discussion"
        intent, spec, imm, cap = 0, 1 if has_violent_cues else 0, 0, 0
        base = 6 if has_violent_cues else 0

    # Rabat rubric sum
    rabat_sum = intent * 4.0 + spec * 3.0 + imm * 4.0 + cap * 2.0 + 1.0 * 1.0 + 1.0 * 2.0
    raw_score = round(base + (rabat_sum * 0.7))
    score = max(0, min(100, raw_score))

    overrule_applied = None

    # CRITICAL GATING: If entity is SPEAKER or reported news SUBJECT, enforce R3 News Gating
    if role in ("SPEAKER", "SUBJECT") or stance in ("NEUTRAL", "DEFENSIVE"):
        score = min(score, 20)
        overrule_applied = "R3_NEWS_GATING"
    else:
        # Entity is explicit TARGET
        if threat_class in ("T1_Direct", "T2_Incite") and spec >= 2 and imm >= 2:
            if score < 80:
                score = 80
                overrule_applied = "R1_DIRECT_THREAT"
        elif threat_class == "T3_Doxxing" and stance == "HOSTILE":
            if score < 75:
                score = 75
                overrule_applied = "R2_DOXXING_OVERRULE"

    if score >= 80:
        posture = "CRITICAL"
    elif score >= 60:
        posture = "HIGH"
    elif score >= 40:
        posture = "MEDIUM"
    else:
        posture = "LOW"

    if role == "SPEAKER":
        explanation = f"Entity '{clean_ent}' is identified as author/speaker. R3 News Gating applied; threat-to posture is LOW."
    elif role == "SUBJECT":
        if has_violent_cues:
            explanation = f"Entity '{clean_ent}' is referenced in contextual reporting of security events. Entity is not the target; threat-to posture is LOW."
        else:
            explanation = f"Entity '{clean_ent}' mentioned in routine political discourse or media coverage. No directed threat detected."
    else:
        explanation = f"CRITICAL: Entity '{clean_ent}' is identified as the explicit TARGET of physical threat/hostility cues."

    return {
        "score": score,
        "posture": posture,
        "role": role,
        "stance": stance,
        "threat_class": threat_class,
        "threat_name": threat_name,
        "overrule_applied": overrule_applied,
        "explanation": explanation,
        "rubric": {
            "intent": intent,
            "specificity": spec,
            "imminence": imm,
            "capability": cap
        }
    }


def compute_entity_risk_profile(
    entity_name: str,
    category: Optional[str] = "PERSON",
    subcategory: Optional[str] = None
) -> Dict[str, Any]:
    """
    Computes overall risk profile for an entity across all gathered posts.
    """
    clean_name = entity_name.strip()
    post_res = get_entity_posts(clean_name, limit=20)
    posts = post_res.get("posts", [])

    if not posts:
        return {
            "entity_name": clean_name,
            "category": category or "PERSON",
            "subcategory": subcategory or "General",
            "has_posts": False,
            "risk_score": 0,
            "posture": "AWAITING_INGESTION",
            "threat_class": "N0_Neutral",
            "threat_name": "Awaiting Ingestion",
            "role": "SUBJECT",
            "stance": "NEUTRAL",
            "confidence": 50,
            "explanation": "Active stream listeners are monitoring for this entity across 23 platform feeds. Risk profile will generate automatically upon ingestion.",
            "rubric": {"intent": 0, "specificity": 0, "imminence": 0, "capability": 0},
            "analyzed_posts_count": 0,
            "critical_count": 0,
            "high_count": 0,
            "top_posts": []
        }

    evaluated_posts = []
    max_score = 0
    top_eval = None
    critical_count = 0
    high_count = 0

    for p in posts:
        eval_res = evaluate_single_post_threat(
            clean_name,
            (p.get("text") or "") + " " + (p.get("translated_text") or ""),
            p.get("author") or "",
            category or "PERSON"
        )
        p_score = eval_res["score"]
        if p_score >= 80:
            critical_count += 1
        elif p_score >= 60:
            high_count += 1

        if p_score > max_score or top_eval is None:
            max_score = p_score
            top_eval = eval_res

        evaluated_posts.append({
            **p,
            "threat_eval": eval_res
        })

    # Confidence calculation: sample size + clarity
    sample_factor = min(len(posts) * 5, 20)
    conf = min(96, max(65, 75 + sample_factor - (5 if top_eval["posture"] == "LOW" else 0)))

    return {
        "entity_name": clean_name,
        "category": category or "PERSON",
        "subcategory": subcategory or "General",
        "has_posts": True,
        "risk_score": top_eval["score"],
        "posture": top_eval["posture"],
        "threat_class": top_eval["threat_class"],
        "threat_name": top_eval["threat_name"],
        "role": top_eval["role"],
        "stance": top_eval["stance"],
        "confidence": conf,
        "overrule_applied": top_eval["overrule_applied"],
        "explanation": top_eval["explanation"],
        "rubric": top_eval["rubric"],
        "analyzed_posts_count": len(posts),
        "critical_count": critical_count,
        "high_count": high_count,
        "top_posts": evaluated_posts[:5]
    }


# ==============================================================================
# USER WATCHLIST & ADMIN AUDIT MANAGEMENT
# ==============================================================================

def sync_and_calculate_risk_profiles(window_days: int = 7, limit: int = 80) -> int:
    """
    Scans the most prominent entities and generates rolling window risk profiles.
    Decays and refreshes threat scores based on the rolling post window.
    """
    with engine.begin() as conn:
        q = text("""
            SELECT entity_name, category, subcategory, SUM(mention_count) as total_mentions
            FROM entity_tracking_summary
            WHERE post_date >= CURRENT_DATE - INTERVAL '30 days'
            GROUP BY entity_name, category, subcategory
            ORDER BY total_mentions DESC
            LIMIT :lim
        """)
        entities = conn.execute(q, {"lim": limit}).fetchall()

    updated = 0
    with engine.begin() as conn:
        for r in entities:
            ename, cat, subcat, mentions = r[0], r[1], r[2], int(r[3] or 0)
            risk = compute_entity_risk_profile(ename, cat, subcat)
            sev = risk.get("posture") or "LOW"
            if sev == "AWAITING_INGESTION":
                sev = "LOW"
            score = risk.get("risk_score") or 0
            conf = risk.get("confidence") or 80
            role = risk.get("role") or "SUBJECT"
            t_class = risk.get("threat_class") or "T8_General"
            t_name = risk.get("threat_name") or "General"
            expl = risk.get("explanation") or ""
            rubric = risk.get("rubric") or {}
            intent = rubric.get("intent", 0)
            spec = rubric.get("specificity", 0)
            imm = rubric.get("imminence", 0)
            cap = rubric.get("capability", 0)
            crit_cnt = risk.get("critical_count", 0)
            high_cnt = risk.get("high_count", 0)

            conn.execute(text("""
                INSERT INTO entity_risk_profiles (
                    entity_name, category, subcategory, severity, risk_score, confidence, role,
                    threat_class, threat_name, explanation, intent, specificity, imminence, capability,
                    mention_count, critical_count, high_count, window_days, calculated_at, valid_until
                ) VALUES (
                    :ename, :cat, :subcat, :sev, :score, :conf, :role,
                    :t_class, :t_name, :expl, :intent, :spec, :imm, :cap,
                    :mentions, :crit_cnt, :high_cnt, :wd, NOW(), NOW() + INTERVAL '7 days'
                )
                ON CONFLICT (entity_name, category, window_days) DO UPDATE SET
                    severity = EXCLUDED.severity,
                    risk_score = EXCLUDED.risk_score,
                    confidence = EXCLUDED.confidence,
                    role = EXCLUDED.role,
                    threat_class = EXCLUDED.threat_class,
                    threat_name = EXCLUDED.threat_name,
                    explanation = EXCLUDED.explanation,
                    intent = EXCLUDED.intent,
                    specificity = EXCLUDED.specificity,
                    imminence = EXCLUDED.imminence,
                    capability = EXCLUDED.capability,
                    mention_count = EXCLUDED.mention_count,
                    critical_count = EXCLUDED.critical_count,
                    high_count = EXCLUDED.high_count,
                    calculated_at = NOW(),
                    valid_until = NOW() + INTERVAL '7 days',
                    updated_at = NOW()
            """), {
                "ename": ename,
                "cat": cat,
                "subcat": subcat or "General",
                "sev": sev,
                "score": score,
                "conf": conf,
                "role": role,
                "t_class": t_class,
                "t_name": t_name,
                "expl": expl,
                "intent": intent,
                "spec": spec,
                "imm": imm,
                "cap": cap,
                "mentions": mentions,
                "crit_cnt": crit_cnt,
                "high_cnt": high_cnt,
                "wd": window_days
            })
            updated += 1
    return updated


def get_risk_profiles_feed(
    category: Optional[str] = None,
    severity: Optional[str] = None,
    search: Optional[str] = None,
    window_days: int = 7,
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
    page: int = 1,
    page_size: int = 20,
    refresh: bool = False
) -> Dict[str, Any]:
    """
    Retrieves entity threat risk profiles for the Risk Profiling tab.
    By default filters to CRITICAL, HIGH, and MEDIUM severities (excluding LOW).
    """
    if from_date and to_date:
        try:
            d_from = datetime.strptime(from_date, "%Y-%m-%d").date()
            d_to = datetime.strptime(to_date, "%Y-%m-%d").date()
            diff_days = max(1, (d_to - d_from).days)
            window_days = diff_days
        except Exception:
            pass

    with engine.begin() as conn:
        cnt_row = conn.execute(text("SELECT COUNT(*) FROM entity_risk_profiles WHERE window_days = :wd"), {"wd": window_days}).fetchone()
        cached_count = cnt_row[0] if cnt_row else 0

    if cached_count < 10 or refresh:
        sync_and_calculate_risk_profiles(window_days=window_days)

    with engine.begin() as conn:
        where_clauses = ["p.window_days = :wd"]
        params: Dict[str, Any] = {"wd": window_days}

        if category and category.strip().upper() != "ALL":
            where_clauses.append("p.category = :cat")
            params["cat"] = category.strip().upper()

        effective_sev_expr = "CASE WHEN p.is_overridden AND p.override_status = 'approved' THEN p.override_severity ELSE p.severity END"

        # Default filter: CRITICAL, HIGH, MEDIUM (omits LOW as requested)
        if not severity or severity.upper() == "ALL_RISK":
            where_clauses.append(f"{effective_sev_expr} IN ('CRITICAL', 'HIGH', 'MEDIUM')")
        elif severity.upper() in ("CRITICAL", "HIGH", "MEDIUM", "LOW"):
            where_clauses.append(f"{effective_sev_expr} = :sev")
            params["sev"] = severity.upper()

        if search and search.strip():
            s_clause = _build_multi_entity_search_clause(search, "p.entity_name", params, prefix="rfsearch")
            if s_clause:
                where_clauses.append(s_clause)

        where_sql = " AND ".join(where_clauses)

        # Count distribution for stats header
        stats_q = text(f"""
            SELECT 
                COUNT(*) FILTER (WHERE {effective_sev_expr} = 'CRITICAL') as crit_cnt,
                COUNT(*) FILTER (WHERE {effective_sev_expr} = 'HIGH') as high_cnt,
                COUNT(*) FILTER (WHERE {effective_sev_expr} = 'MEDIUM') as med_cnt,
                COUNT(*) as total_cnt
            FROM entity_risk_profiles p
            WHERE p.window_days = :wd
        """)
        stats_row = conn.execute(stats_q, {"wd": window_days}).fetchone()
        counts = {
            "critical": stats_row[0] if stats_row else 0,
            "high": stats_row[1] if stats_row else 0,
            "medium": stats_row[2] if stats_row else 0,
            "total_risk": (stats_row[0] or 0) + (stats_row[1] or 0) + (stats_row[2] or 0)
        }

        # Total matching current filter
        total_q = text(f"SELECT COUNT(*) FROM entity_risk_profiles p WHERE {where_sql}")
        total = conn.execute(total_q, params).scalar() or 0

        # Paginated items
        offset = max(0, (page - 1) * page_size)
        params["limit"] = page_size
        params["offset"] = offset

        feed_q = text(f"""
            SELECT 
                p.id, p.entity_name, p.category, p.subcategory,
                {effective_sev_expr} as effective_severity,
                p.risk_score, p.confidence, p.role, p.threat_class, p.threat_name,
                p.explanation, p.intent, p.specificity, p.imminence, p.capability,
                p.mention_count, p.critical_count, p.high_count, p.window_days,
                p.calculated_at, p.valid_until, p.is_overridden, p.override_severity,
                p.override_status, p.override_proposed_by, p.override_reason,
                p.override_reviewed_by, p.override_reviewed_at
            FROM entity_risk_profiles p
            WHERE {where_sql}
            ORDER BY 
                CASE {effective_sev_expr} 
                    WHEN 'CRITICAL' THEN 1 
                    WHEN 'HIGH' THEN 2 
                    WHEN 'MEDIUM' THEN 3 
                    ELSE 4 
                END, 
                p.risk_score DESC, 
                p.mention_count DESC
            LIMIT :limit OFFSET :offset
        """)
        rows = conn.execute(feed_q, params).fetchall()

        items = []
        for r in rows:
            items.append({
                "id": r[0],
                "entity_name": r[1],
                "category": r[2],
                "subcategory": r[3],
                "severity": r[4],
                "risk_score": r[5],
                "confidence": r[6],
                "role": r[7],
                "threat_class": r[8],
                "threat_name": r[9],
                "explanation": r[10],
                "rubric": {
                    "intent": r[11],
                    "specificity": r[12],
                    "imminence": r[13],
                    "capability": r[14],
                },
                "mention_count": r[15],
                "critical_count": r[16],
                "high_count": r[17],
                "window_days": r[18],
                "calculated_at": str(r[19]),
                "valid_until": str(r[20]),
                "is_overridden": bool(r[21]),
                "override_severity": r[22],
                "override_status": r[23],
                "override_proposed_by": r[24],
                "override_reason": r[25],
                "override_reviewed_by": r[26],
                "override_reviewed_at": str(r[27]) if r[27] else None,
                "is_verified": bool(r[21] and r[23] == 'approved'),
                "verified_by": r[26],
                "verified_at": str(r[27]) if r[27] else None,
            })

        total_pages = max(1, (total + page_size - 1) // page_size)
        return {
            "items": items,
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
            "counts": counts,
            "window_days": window_days,
            "from_date": from_date,
            "to_date": to_date,
        }


def challenge_entity_severity(
    entity_name: str,
    proposed_severity: str,
    reason: str,
    category: Optional[str] = None,
    user_id: str = "analyst",
    apply_immediately: bool = False
) -> Dict[str, Any]:
    """
    Submits a challenge or adjustment against an entity's evaluated severity posture.
    Admins can apply immediately; regular users submit for review.
    """
    clean_name = entity_name.strip()
    clean_sev = proposed_severity.strip().upper()
    if clean_sev not in ("CRITICAL", "HIGH", "MEDIUM", "LOW"):
        raise ValueError(f"Invalid severity value: {proposed_severity}")

    # Guard: check if entity is already verified and locked by admin
    if not apply_immediately:
        with engine.begin() as conn:
            chk = conn.execute(text("""
                SELECT is_verified, verified_by, verified_at 
                FROM entity_tracking_summary 
                WHERE LOWER(TRIM(entity_name)) = LOWER(:ename) AND is_verified = TRUE
                LIMIT 1
            """), {"ename": clean_name}).fetchone()
            if not chk:
                chk = conn.execute(text("""
                    SELECT TRUE, reviewed_by, reviewed_at
                    FROM entity_corrections_audit
                    WHERE LOWER(TRIM(entity_name)) = LOWER(:ename) AND status IN ('corrected', 'approved_override')
                    ORDER BY reviewed_at DESC NULLS LAST
                    LIMIT 1
                """), {"ename": clean_name}).fetchone()

            if chk and chk[0]:
                return {
                    "status": "already_verified",
                    "is_verified": True,
                    "verified_by": chk[1],
                    "verified_at": str(chk[2]) if chk[2] else None,
                    "message": f"Threat posture for '{clean_name}' has already been verified and locked by administrator @{chk[1] or 'admin'}. Further challenges are locked."
                }

    with engine.begin() as conn:
        if apply_immediately:
            # Immediate admin override
            conn.execute(text("""
                UPDATE entity_risk_profiles
                SET is_overridden = TRUE,
                    override_severity = :prop_sev,
                    override_status = 'approved',
                    override_proposed_by = :uid,
                    override_reason = :reason,
                    override_reviewed_by = :uid,
                    override_reviewed_at = NOW(),
                    updated_at = NOW()
                WHERE LOWER(TRIM(entity_name)) = LOWER(:ename)
            """), {"ename": clean_name, "prop_sev": clean_sev, "uid": user_id, "reason": reason or ""})

            # Record in audit log
            conn.execute(text("""
                INSERT INTO entity_corrections_audit (
                    entity_name, category, subcategory, reported_by, feedback_type,
                    user_comment, status, admin_notes, reviewed_at, reviewed_by, created_at
                ) VALUES (
                    :ename, :cat, :prop_sev, :uid, 'severity_override',
                    :reason, 'approved_override', :notes, NOW(), :uid, NOW()
                )
            """), {
                "ename": clean_name,
                "cat": category or "PERSON",
                "prop_sev": clean_sev,
                "uid": user_id,
                "reason": reason or "",
                "notes": f"Immediate severity override to {clean_sev} approved by {user_id}"
            })
            return {
                "status": "success",
                "action": "approved_immediately",
                "message": f"Entity '{clean_name}' severity updated to {clean_sev}."
            }

        # Regular user submission for admin review
        conn.execute(text("""
            UPDATE entity_risk_profiles
            SET override_severity = :prop_sev,
                override_status = 'pending',
                override_proposed_by = :uid,
                override_reason = :reason,
                updated_at = NOW()
            WHERE LOWER(TRIM(entity_name)) = LOWER(:ename)
        """), {"ename": clean_name, "prop_sev": clean_sev, "uid": user_id, "reason": reason or ""})

        conn.execute(text("""
            INSERT INTO entity_corrections_audit (
                entity_name, category, subcategory, reported_by, feedback_type,
                user_comment, status, created_at
            ) VALUES (
                :ename, :cat, :prop_sev, :uid, 'severity_override',
                :reason, 'pending', NOW()
            )
        """), {
            "ename": clean_name,
            "cat": category or "PERSON",
            "prop_sev": clean_sev,
            "uid": user_id,
            "reason": reason or ""
        })
        return {
            "status": "success",
            "action": "pending_review",
            "message": f"Severity challenge for '{clean_name}' submitted for administrative review."
        }


def get_user_watchlist(user_id: str = "analyst") -> List[Dict[str, Any]]:
    """Returns the user's saved entities of interest."""
    with engine.begin() as conn:
        scols = _get_summary_cols(conn)
        supp_join = "AND COALESCE(s.is_suppressed, FALSE) = FALSE" if "is_suppressed" in scols else ""
        q = text(f"""
            SELECT w.id, w.entity_name, w.category, w.subcategory, w.notes, w.is_custom, w.created_at,
                   COALESCE(SUM(s.mention_count), 0) as total_mentions,
                   COALESCE(ROUND(AVG(s.avg_score)::numeric, 3), 0) as avg_confidence,
                   ARRAY_AGG(DISTINCT s.platform) FILTER (WHERE s.platform IS NOT NULL) as platforms,
                   MAX(s.post_date) as last_seen
            FROM user_entity_watchlist w
            LEFT JOIN entity_tracking_summary s 
              ON LOWER(TRIM(w.entity_name)) = LOWER(TRIM(s.entity_name))
                 {supp_join}
            WHERE w.user_id = :uid
            GROUP BY w.id, w.entity_name, w.category, w.subcategory, w.notes, w.is_custom, w.created_at
            ORDER BY w.created_at DESC
        """)
        rows = conn.execute(q, {"uid": user_id}).fetchall()
        results = []
        for r in rows:
            ename = r[1]
            cat = r[2] or "PERSON"
            subcat = r[3] or "General"
            mentions = int(r[7])
            has_posts = mentions > 0

            risk = compute_entity_risk_profile(ename, cat, subcat)

            results.append({
                "id": r[0],
                "entity_name": ename,
                "category": cat,
                "subcategory": subcat,
                "notes": r[4] or "",
                "is_custom": bool(r[5]),
                "created_at": str(r[6]),
                "total_mentions": mentions,
                "avg_confidence": float(r[8]),
                "platforms": r[9] or [],
                "last_seen": str(r[10]) if r[10] else None,
                "has_posts": has_posts,
                "risk_profile": risk
            })
        return results


def add_to_watchlist(
    entity_name: str,
    category: Optional[str] = None,
    subcategory: Optional[str] = None,
    notes: Optional[str] = None,
    is_custom: bool = False,
    user_id: str = "analyst"
) -> Dict[str, Any]:
    """Adds an entity to user's watchlist."""
    clean_name = entity_name.strip()
    with engine.begin() as conn:
        if not category:
            cat_row = conn.execute(
                text("SELECT category, subcategory FROM entity_tracking_summary WHERE LOWER(TRIM(entity_name)) = LOWER(:ename) LIMIT 1"),
                {"ename": clean_name}
            ).fetchone()
            if cat_row:
                category = cat_row[0]
                subcategory = cat_row[1]
            else:
                category = "PERSON"
                subcategory = "General"

        conn.execute(text("""
            INSERT INTO user_entity_watchlist (user_id, entity_name, category, subcategory, notes, is_custom, created_at, updated_at)
            VALUES (:uid, :ename, :cat, :subcat, :notes, :cust, NOW(), NOW())
            ON CONFLICT (user_id, entity_name) DO UPDATE 
            SET category = EXCLUDED.category, subcategory = EXCLUDED.subcategory, notes = EXCLUDED.notes, updated_at = NOW()
        """), {
            "uid": user_id,
            "ename": clean_name,
            "cat": category or "PERSON",
            "subcat": subcategory or "General",
            "notes": notes or "",
            "cust": is_custom
        })
    return {"status": "success", "entity_name": clean_name}


def remove_from_watchlist(entity_name: str, user_id: str = "analyst") -> bool:
    """Removes an entity from user's watchlist."""
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM user_entity_watchlist WHERE user_id = :uid AND LOWER(TRIM(entity_name)) = LOWER(:ename)"), {
            "uid": user_id,
            "ename": entity_name.strip()
        })
    return True


def submit_entity_feedback(
    entity_name: str,
    feedback_type: str,
    user_comment: Optional[str] = None,
    category: Optional[str] = None,
    subcategory: Optional[str] = None,
    platform: Optional[str] = None,
    post_id: Optional[str] = None,
    reported_by: str = "analyst",
    corrected_category: Optional[str] = None,
    corrected_subcategory: Optional[str] = None,
    apply_immediately: bool = False
) -> Dict[str, Any]:
    """Submits a user feedback report on a wrongly collected or misclassified entity, with optional immediate reclassification."""
    clean_name = entity_name.strip()

    # Guard: check if entity is already verified and locked by admin
    with engine.begin() as conn:
        chk = conn.execute(text("""
            SELECT is_verified, verified_by, verified_at 
            FROM entity_tracking_summary 
            WHERE LOWER(TRIM(entity_name)) = LOWER(:ename) AND is_verified = TRUE
            LIMIT 1
        """), {"ename": clean_name}).fetchone()
        if not chk:
            chk = conn.execute(text("""
                SELECT TRUE, reviewed_by, reviewed_at
                FROM entity_corrections_audit
                WHERE LOWER(TRIM(entity_name)) = LOWER(:ename) AND status IN ('corrected', 'approved_override', 'approved_removed')
                ORDER BY reviewed_at DESC NULLS LAST
                LIMIT 1
            """), {"ename": clean_name}).fetchone()

        if chk and chk[0]:
            return {
                "status": "already_verified",
                "is_verified": True,
                "verified_by": chk[1],
                "verified_at": str(chk[2]) if chk[2] else None,
                "message": f"Entity '{clean_name}' has already been verified and approved by administrator @{chk[1] or 'admin'}. Further modification requests are locked."
            }

    with engine.begin() as conn:
        if apply_immediately and corrected_category:
            # Reclassify directly in summary table
            new_subcat = corrected_subcategory or subcategory or "general"
            conn.execute(text("""
                UPDATE entity_tracking_summary 
                SET category = :new_cat, subcategory = :new_subcat, is_valid = TRUE, is_suppressed = FALSE 
                WHERE LOWER(TRIM(entity_name)) = LOWER(:ename)
            """), {"new_cat": corrected_category, "new_subcat": new_subcat, "ename": clean_name})

            # Record resolution in audit table for model training dataset
            conn.execute(text("""
                INSERT INTO entity_corrections_audit (
                    entity_name, category, subcategory, platform, post_id, reported_by, 
                    feedback_type, user_comment, status, corrected_category, corrected_subcategory, 
                    admin_notes, reviewed_at, reviewed_by, created_at
                )
                VALUES (
                    :ename, :cat, :subcat, :plat, :pid, :rep, 
                    :fb, :comm, 'corrected', :new_cat, :new_subcat, 
                    'Direct reclassification applied by user/analyst', NOW(), :rep, NOW()
                )
            """), {
                "ename": clean_name,
                "cat": category,
                "subcat": subcategory,
                "plat": platform,
                "pid": str(post_id) if post_id else None,
                "rep": reported_by,
                "fb": feedback_type,
                "comm": user_comment or "",
                "new_cat": corrected_category,
                "new_subcat": new_subcat,
            })
            _OVERVIEW_CACHE.clear()
            return {
                "status": "success",
                "action": "reclassified_immediately",
                "message": f"Entity '{clean_name}' reclassified to {corrected_category} / {new_subcat} and saved for model training."
            }

        # Submit for admin review queue
        conn.execute(text("""
            INSERT INTO entity_corrections_audit (
                entity_name, category, subcategory, platform, post_id, reported_by, 
                feedback_type, user_comment, status, corrected_category, corrected_subcategory, created_at
            )
            VALUES (:ename, :cat, :subcat, :plat, :pid, :rep, :fb, :comm, 'pending', :new_cat, :new_subcat, NOW())
        """), {
            "ename": clean_name,
            "cat": category,
            "subcat": subcategory,
            "plat": platform,
            "pid": str(post_id) if post_id else None,
            "rep": reported_by,
            "fb": feedback_type,
            "comm": user_comment or "",
            "new_cat": corrected_category,
            "new_subcat": corrected_subcategory,
        })
    return {"status": "success", "action": "pending_review", "message": f"Report for '{clean_name}' recorded for administrative review."}


def get_admin_reports(status: Optional[str] = None, limit: int = 50, user_filter: Optional[str] = None) -> List[Dict[str, Any]]:
    """Fetches reports for administrator review or user submission tracking."""
    with engine.begin() as conn:
        where = "WHERE 1=1"
        params: Dict[str, Any] = {"lim": limit}
        if status:
            where += " AND status = :status"
            params["status"] = status
        if user_filter:
            where += " AND (reported_by = :ufilt OR LOWER(TRIM(reported_by)) = LOWER(TRIM(:ufilt)))"
            params["ufilt"] = user_filter
        q = text(f"""
            SELECT id, entity_name, category, subcategory, platform, post_id, reported_by, feedback_type, 
                   user_comment, status, admin_notes, is_suppressed, created_at, reviewed_at, reviewed_by,
                   corrected_category, corrected_subcategory, corrected_entity_name
            FROM entity_corrections_audit
            {where}
            ORDER BY created_at DESC
            LIMIT :lim
        """)
        rows = conn.execute(q, params).fetchall()
        return [{
            "id": r[0],
            "entity_name": r[1],
            "category": r[2],
            "subcategory": r[3],
            "platform": r[4],
            "post_id": r[5],
            "reported_by": r[6],
            "submitted_by": r[6],
            "feedback_type": r[7],
            "user_comment": r[8],
            "status": r[9],
            "admin_notes": r[10],
            "is_suppressed": bool(r[11]),
            "created_at": str(r[12]),
            "reviewed_at": str(r[13]) if r[13] else None,
            "reviewed_by": r[14],
            "corrected_category": r[15],
            "corrected_subcategory": r[16],
            "corrected_entity_name": r[17],
        } for r in rows]


def get_entity_verification_history(entity_name: str) -> List[Dict[str, Any]]:
    """Returns chronological audit and verification history for an entity."""
    clean_name = entity_name.strip()
    with engine.begin() as conn:
        q = text("""
            SELECT id, entity_name, category, subcategory, platform, post_id, reported_by, feedback_type, 
                   user_comment, status, admin_notes, is_suppressed, created_at, reviewed_at, reviewed_by,
                   corrected_category, corrected_subcategory, corrected_entity_name
            FROM entity_corrections_audit
            WHERE LOWER(TRIM(entity_name)) = LOWER(:ename)
            ORDER BY created_at DESC
        """)
        rows = conn.execute(q, {"ename": clean_name}).fetchall()
        return [{
            "id": r[0],
            "entity_name": r[1],
            "category": r[2],
            "subcategory": r[3],
            "platform": r[4],
            "post_id": r[5],
            "reported_by": r[6],
            "submitted_by": r[6],
            "feedback_type": r[7],
            "user_comment": r[8],
            "status": r[9],
            "admin_notes": r[10],
            "is_suppressed": bool(r[11]),
            "created_at": str(r[12]),
            "reviewed_at": str(r[13]) if r[13] else None,
            "reviewed_by": r[14],
            "corrected_category": r[15],
            "corrected_subcategory": r[16],
            "corrected_entity_name": r[17],
        } for r in rows]


def review_admin_report(
    report_id: int,
    action: str,
    admin_notes: Optional[str] = None,
    corrected_entity_name: Optional[str] = None,
    corrected_category: Optional[str] = None,
    corrected_subcategory: Optional[str] = None,
    reviewed_by: str = "admin"
) -> Dict[str, Any]:
    """Admin review action: approve removal, correct entity, or reject report."""
    with engine.begin() as conn:
        row = conn.execute(text("""
            SELECT entity_name, category, subcategory, corrected_category, corrected_subcategory 
            FROM entity_corrections_audit WHERE id = :rid
        """), {"rid": report_id}).fetchone()
        if not row:
            raise ValueError(f"Report ID {report_id} not found.")
        ename = row[0]

        if action == "approve_removal":
            conn.execute(text("UPDATE entity_tracking_summary SET is_suppressed = TRUE, is_valid = FALSE WHERE LOWER(TRIM(entity_name)) = LOWER(:ename)"), {"ename": ename.strip()})
            conn.execute(text("""
                UPDATE entity_corrections_audit 
                SET status = 'approved_removed', is_suppressed = TRUE, admin_notes = :notes, reviewed_at = NOW(), reviewed_by = :rev
                WHERE id = :rid
            """), {"rid": report_id, "notes": admin_notes or "Approved removal of invalid entity.", "rev": reviewed_by})
            _OVERVIEW_CACHE.clear()
            return {"status": "success", "action": "approved_removal", "entity_name": ename}

        elif action == "correct":
            new_name = (corrected_entity_name or ename).strip()
            new_cat = corrected_category or row[3] or row[1] or "PERSON"
            new_subcat = corrected_subcategory or row[4] or row[2] or "General"
            upd = conn.execute(text("""
                UPDATE entity_tracking_summary 
                SET entity_name = :new_name, category = :new_cat, subcategory = :new_subcat, 
                    is_valid = TRUE, is_suppressed = FALSE,
                    is_verified = TRUE, verified_by = :rev, verified_at = NOW()
                WHERE LOWER(TRIM(entity_name)) = LOWER(:ename)
            """), {"new_name": new_name, "new_cat": new_cat, "new_subcat": new_subcat, "ename": ename.strip(), "rev": reviewed_by})
            if upd.rowcount == 0:
                conn.execute(text("""
                    INSERT INTO entity_tracking_summary (
                        platform, entity_name, category, subcategory, mention_count, avg_score, 
                        is_valid, is_suppressed, is_verified, verified_by, verified_at
                    ) VALUES (
                        'all', :new_name, :new_cat, :new_subcat, 1, 0.95,
                        TRUE, FALSE, TRUE, :rev, NOW()
                    )
                """), {"new_name": new_name, "new_cat": new_cat, "new_subcat": new_subcat, "rev": reviewed_by})

            conn.execute(text("""
                UPDATE entity_risk_profiles
                SET category = :new_cat, subcategory = :new_subcat, updated_at = NOW()
                WHERE LOWER(TRIM(entity_name)) = LOWER(:ename)
            """), {"new_cat": new_cat, "new_subcat": new_subcat, "ename": ename.strip()})
            conn.execute(text("""
                UPDATE entity_corrections_audit 
                SET status = 'corrected', corrected_entity_name = :new_name, corrected_category = :new_cat, corrected_subcategory = :new_subcat,
                    admin_notes = :notes, reviewed_at = NOW(), reviewed_by = :rev
                WHERE id = :rid
            """), {"rid": report_id, "new_name": new_name, "new_cat": new_cat, "new_subcat": new_subcat, "notes": admin_notes or f"Reclassified to {new_cat} / {new_subcat}.", "rev": reviewed_by})
            _OVERVIEW_CACHE.clear()
            return {"status": "success", "action": "corrected", "entity_name": new_name, "category": new_cat, "subcategory": new_subcat}

        elif action == "approve_override":
            prop_sev = (corrected_category or row[2] or "MEDIUM").strip().upper()
            upd = conn.execute(text("""
                UPDATE entity_tracking_summary
                SET is_verified = TRUE, verified_by = :rev, verified_at = NOW()
                WHERE LOWER(TRIM(entity_name)) = LOWER(:ename)
            """), {"ename": ename.strip(), "rev": reviewed_by})
            if upd.rowcount == 0:
                conn.execute(text("""
                    INSERT INTO entity_tracking_summary (
                        platform, entity_name, category, subcategory, mention_count, avg_score, 
                        is_valid, is_suppressed, is_verified, verified_by, verified_at
                    ) VALUES (
                        'all', :ename, :cat, :subcat, 1, 0.95,
                        TRUE, FALSE, TRUE, :rev, NOW()
                    )
                """), {"ename": ename.strip(), "cat": row[1] or "PERSON", "subcat": row[2] or "General", "rev": reviewed_by})
            conn.execute(text("""
                UPDATE entity_risk_profiles
                SET is_overridden = TRUE,
                    override_severity = :prop_sev,
                    override_status = 'approved',
                    override_reviewed_by = :rev,
                    override_reviewed_at = NOW(),
                    updated_at = NOW()
                WHERE LOWER(TRIM(entity_name)) = LOWER(:ename)
            """), {"ename": ename.strip(), "prop_sev": prop_sev, "rev": reviewed_by})
            conn.execute(text("""
                UPDATE entity_corrections_audit 
                SET status = 'approved_override', admin_notes = :notes, reviewed_at = NOW(), reviewed_by = :rev
                WHERE id = :rid
            """), {"rid": report_id, "notes": admin_notes or f"Approved severity adjustment to {prop_sev}.", "rev": reviewed_by})
            return {"status": "success", "action": "approved_override", "entity_name": ename, "severity": prop_sev}

        elif action == "reject":
            conn.execute(text("""
                UPDATE entity_risk_profiles
                SET override_status = 'rejected',
                    updated_at = NOW()
                WHERE LOWER(TRIM(entity_name)) = LOWER(:ename)
            """), {"ename": ename.strip()})
            conn.execute(text("""
                UPDATE entity_corrections_audit 
                SET status = 'rejected', admin_notes = :notes, reviewed_at = NOW(), reviewed_by = :rev
                WHERE id = :rid
            """), {"rid": report_id, "notes": admin_notes or "Report dismissed / entity verified valid.", "rev": reviewed_by})
            return {"status": "success", "action": "rejected", "entity_name": ename}
        else:
            raise ValueError(f"Unknown action: {action}")
