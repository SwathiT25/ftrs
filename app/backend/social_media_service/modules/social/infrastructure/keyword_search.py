"""Postgres full-text (ts_rank) keyword search, the other half of hybrid
retrieval alongside FAISS vector search. Each platform table has a generated
`text_search tsvector` column with a GIN index.

Two fixes over the original implementation:

1. **OR semantics.** The query is built by `tsquery.build_tsquery()` and run
   through `websearch_to_tsquery`, so a multi-term keyword query no longer
   requires *every* term to appear in one document. See tsquery.py for why
   swapping `plainto_tsquery` -> `websearch_to_tsquery` alone does not achieve
   this.

2. **Per-row text-search config.** Platforms carrying a `language` column
   (snapchat, telegram, twitter) select their regconfig per row instead of having
   'english' hardcoded over multilingual content. Unknown/sentinel languages
   resolve to 'simple' (no stemming) rather than being stemmed as English.

KNOWN LIMITATION - deliberately flagged, not silently half-fixed
----------------------------------------------------------------
`text_search` is a *generated* column: its tsvector was built once, at write
time, with a single fixed config baked into the column definition. This module
can only choose the config used to parse the **query**. Query and document
configs therefore need not agree, and when they disagree, stemmed forms won't
line up (a 'simple' query for "borders" will not match an english-stemmed
document lexeme "border").

Consequences, and why this is still the right change:
  - The 7 platforms with no `language` column keep 'english' on the query side,
    which preserves the previous behaviour exactly - no regression.
  - The 3 platforms that declare a language (snapchat, telegram, twitter) get
    'simple' when that language is unknown or has no Postgres stemmer, which is
    strictly better than stemming non-English text with English rules.

Fully fixing per-language search requires a migration that regenerates
`text_search` per row's language (or adds a second per-language tsvector
column). Until then, confirm the generated column's actual config with:

    SELECT pg_get_expr(d.adbin, d.adrelid)
    FROM pg_attrdef d JOIN pg_attribute a
      ON a.attrelid = d.adrelid AND a.attnum = d.adnum
    WHERE a.attrelid = 'telegram_posts'::regclass AND a.attname = 'text_search';
"""
import logging

from social_media_service.modules.social.domain.platforms import (
    LANGUAGE_TSCONFIG,
    PLATFORMS,
    SIMPLE_TSCONFIG,
    PlatformSpec,
)
from social_media_service.modules.social.pipeline import query_scope
from social_media_service.modules.social.infrastructure.db import dict_cursor, get_connection
from social_media_service.modules.social.pipeline.tsquery import build_tsquery

logger = logging.getLogger(__name__)

# Config used for tables that carry no language column at all. 'english' rather than
# 'simple' on purpose: it matches what this code did before and what the generated
# tsvector was almost certainly built with, so those 7 platforms see no change.
DEFAULT_TSCONFIG = "english"


def _tsconfig_sql(spec: PlatformSpec) -> str:
    """SQL expression yielding the regconfig to parse the query with for each row.

    Built from LANGUAGE_TSCONFIG so the mapping has one source of truth shared with
    `tsconfig_for_language()` (which is the Python-side equivalent used in tests and
    by non-SQL callers).
    """
    if not spec.language_col:
        return f"'{DEFAULT_TSCONFIG}'::regconfig"

    col = spec.language_col
    # Distinct target configs only - several language codes map to the same one, and
    # listing every alias would make the CASE needlessly long.
    whens = []
    for config in sorted(set(LANGUAGE_TSCONFIG.values())):
        aliases = sorted(k for k, v in LANGUAGE_TSCONFIG.items() if v == config)
        alias_list = ", ".join(f"'{a}'" for a in aliases)
        whens.append(f"WHEN lower(btrim(coalesce({col}, ''))) IN ({alias_list}) "
                     f"THEN '{config}'::regconfig")
    # Sentinels ("unknown", "und", ...) and anything unmapped fall through to 'simple':
    # no stemming, no stopword removal, so non-English text is matched as written.
    return "CASE " + " ".join(whens) + f" ELSE '{SIMPLE_TSCONFIG}'::regconfig END"


def keyword_search(query: str, top_k: int = 50,
                    platforms: list[str] | None = None) -> list[dict]:
    """Returns [{"table", "pk", "score", "raw_score", "rank"}, ...] ranked across the
    selected platform tables.

    `score` is normalized **per table** before the global merge. Raw `ts_rank` values
    are not comparable across tables - they depend on document length and lexeme
    density, so a table of short Pinterest titles produces systematically different
    magnitudes than one of long LinkedIn posts. Merging raw values let one table's
    scale dominate the cut to `top_k`. `raw_score` is retained for debugging.

    Returns [] when the query has no searchable terms, so the caller contributes no
    empty ranked list to RRF.
    """
    tsquery = build_tsquery(query)
    if not tsquery:
        logger.debug("keyword_search: no searchable terms in %r, skipping", query)
        return []

    tables = [t for t in (platforms or list(PLATFORMS.keys())) if t in PLATFORMS]
    if not tables:
        return []

    per_table_limit = max(top_k, 20)
    all_hits: list[dict] = []

    conn = get_connection()
    try:
        with dict_cursor(conn) as cur:
            for table in tables:
                spec = PLATFORMS[table]
                cfg = _tsconfig_sql(spec)
                date_sql, date_params = query_scope.sql_filter(spec)
                sql = f"""
                    SELECT {spec.pk_col}::text AS pk,
                           ts_rank({spec.text_search_col},
                                   websearch_to_tsquery({cfg}, %s)) AS score
                    FROM {table}
                    WHERE {spec.text_search_col} @@ websearch_to_tsquery({cfg}, %s)
                    {date_sql}
                    ORDER BY score DESC
                    LIMIT %s
                """
                try:
                    cur.execute(sql, (tsquery, tsquery, *date_params, per_table_limit))
                    rows = cur.fetchall()
                except Exception as e:  # noqa: BLE001 - one table must not sink the search
                    logger.warning("keyword_search failed for %s: %s", table, e)
                    continue

                if not rows:
                    continue
                table_max = max(float(r["score"]) for r in rows) or 1.0
                for row in rows:
                    raw = float(row["score"])
                    all_hits.append({
                        "table": table,
                        "pk": row["pk"],
                        "score": raw / table_max,   # normalized, comparable across tables
                        "raw_score": raw,
                    })
    finally:
        conn.close()

    all_hits.sort(key=lambda h: h["score"], reverse=True)
    top = all_hits[:top_k]
    for rank, h in enumerate(top, start=1):
        h["rank"] = rank
    return top
