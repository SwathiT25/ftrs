"""Turns a fused (table, pk) ranking into a citable evidence pack:
fetches content + metadata from Postgres, applies diversity capping, reranks the
survivors, blends in a recency factor, and returns the final ranked pack with
everything needed for citation and reasoning (url, author, timestamp, hashtags,
engagement, language, platform).

Fixes over the original implementation:

* **Rerank misses no longer score 0.0.** Every candidate is seeded with its
  normalized RRF score first, and rerank results *overwrite* that seed. Previously
  a candidate absent from the rerank response kept no `relevance_score` at all and
  fell through to `0.0`, making its `final_score` just `recency_weight * recency` -
  so if the rerank endpoint ever applied its own `top_n`, most of the pool was
  silently discarded with no error anywhere.

* **Per-platform diversity cap** alongside the per-author one. `youtube_comments`
  is ~72% of the corpus and could otherwise fill the whole candidate pool even
  when several platforms were genuinely searched.

* **Null authors get their own bucket each.** Every sampled reddit row has a NULL
  author; keying the author cap on `(table, None)` collapsed all of them into one
  bucket and capped the entire platform at `max_per_author` items.

* **Missing engagement reads as neutral, not zero.** Platforms that carry no
  usable engagement signal emit `engagement_available=False` so downstream
  reasoning can say "not tracked here" instead of inferring "nobody engaged".

* **Estimated / low-precision timestamps are flagged** (`timestamp_is_estimated`,
  `timestamp_precision`) so recency can't be presented as a real posting time -
  reddit's `posted_at` is really `scraped_at`, and linkedin's is date-only.

* **Ranking constants come from config**, not module-level magic numbers.
"""
import logging
import math
from collections import defaultdict
from datetime import datetime, timezone

from social_media_service.modules.social.application.config import RETRIEVAL
from social_media_service.modules.social.domain.platforms import PLATFORMS, PlatformSpec
from social_media_service.modules.social.pipeline import query_scope
from social_media_service.modules.social.infrastructure.db import dict_cursor, get_connection
from social_media_service.modules.social.infrastructure.embedding_client import rerank

logger = logging.getLogger(__name__)

# Kept as module-level aliases so existing importers keep working; the values now
# come from config (env-tunable) rather than being hardcoded here.
CANDIDATE_POOL_SIZE = RETRIEVAL.candidate_pool_size
DEFAULT_MAX_PER_AUTHOR = RETRIEVAL.max_per_author
DEFAULT_MAX_PER_PLATFORM = RETRIEVAL.max_per_platform
RECENCY_HALF_LIFE_DAYS = RETRIEVAL.recency_half_life_days
RECENCY_WEIGHT = RETRIEVAL.recency_weight
RECENCY_NEUTRAL_SCORE = RETRIEVAL.recency_neutral_score

# Per-document input cap for the reranker call only - not the display cap.
RERANK_TEXT_CAP = RETRIEVAL.rerank_text_cap
# Retry ceilings for `_rerank_with_backoff` when the batch blows the model's
# context window. 200 chars cannot exceed 512 tokens even at 1 char/token, so the
# last attempt is safe for any script.
_RERANK_FALLBACK_CAP = 400
_RERANK_MIN_CAP = 200


def _recency_factor(ts) -> float:
    """Exponential decay on age. A missing timestamp scores neutral rather than 0,
    so platforms with sparse dates aren't punished for a schema gap instead of
    genuine staleness.
    """
    if ts is None:
        return RECENCY_NEUTRAL_SCORE
    try:
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        age_days = (datetime.now(timezone.utc) - ts).total_seconds() / 86400.0
        age_days = max(0.0, age_days)
    except Exception:  # noqa: BLE001 - a non-datetime value must not sink the pack
        return RECENCY_NEUTRAL_SCORE
    return math.pow(0.5, age_days / RECENCY_HALF_LIFE_DAYS)


def _extra_select_exprs(spec: PlatformSpec) -> list[tuple[str, str]]:
    """Returns [(select_expr, result_alias), ...] for optional metadata columns
    this platform actually has. Every platform's coverage differs - reddit has
    none of these, youtube_videos has all of them - so this is built per-spec,
    not assumed uniform.
    """
    exprs = []
    if spec.hashtags_col:
        exprs.append((spec.hashtags_col, "hashtags"))
    if spec.language_col:
        exprs.append((spec.language_col, "language"))
    if spec.verified_col:
        exprs.append((spec.verified_col, "is_verified"))
    if spec.importance_col:
        exprs.append((spec.importance_col, "importance_score"))
    for metric_name, col in spec.engagement_cols.items():
        exprs.append((col, f"eng_{metric_name}"))
    return exprs


def _fetch_content(fused_hits: list[dict]) -> dict[tuple[str, str], dict]:
    """Content fetch is also the date-scope CORRECTNESS BACKSTOP - unlike
    keyword_search.py's own filter (which only bounds what keyword search itself
    contributes), this runs on every fused candidate regardless of whether it came
    from vector search or keyword search. A per-row filter has no way to date-filter before a
    similarity search, so an out-of-window vector hit can only be caught here, at
    content-fetch time. See `query_scope.sql_filter()` for the reddit exception.
    """
    by_table: dict[str, list[str]] = defaultdict(list)
    for h in fused_hits:
        by_table[h["table"]].append(h["pk"])

    content: dict[tuple[str, str], dict] = {}
    conn = get_connection()
    try:
        with dict_cursor(conn) as cur:
            for table, pks in by_table.items():
                spec = PLATFORMS[table]
                url_expr = f"{spec.url_col}" if spec.url_col else f"{spec.pk_col}::text"
                ts_expr = spec.timestamp_col or "NULL"
                author_expr = spec.author_col or "NULL"
                extra = _extra_select_exprs(spec)
                extra_select = "".join(f", {col} AS {alias}" for col, alias in extra)
                date_sql, date_params = query_scope.sql_filter(spec)

                sql = f"""
                    SELECT {spec.pk_col}::text AS pk,
                           {spec.text_expr()} AS text,
                           {url_expr} AS url,
                           {author_expr} AS author,
                           {ts_expr} AS ts
                           {extra_select}
                    FROM {table}
                    WHERE {spec.pk_col}::text = ANY(%s)
                    {date_sql}
                """
                cur.execute(sql, (pks, *date_params))
                for row in cur.fetchall():
                    engagement = {
                        alias[4:]: row[alias]
                        for _, alias in extra
                        if alias.startswith("eng_") and row.get(alias) is not None
                    }
                    entry = {
                        "text": row["text"] or "",
                        "url": row["url"],
                        "author": row["author"],
                        "timestamp": row["ts"],
                        "platform": spec.platform,
                        "hashtags": row.get("hashtags"),
                        "language": row.get("language"),
                        "is_verified": row.get("is_verified"),
                        "importance_score": (
                            float(row["importance_score"])
                            if row.get("importance_score") is not None else None
                        ),
                        "engagement": engagement or None,
                        # Distinguishes "this platform tracks engagement and this post
                        # got none" from "this platform tracks nothing". Without it,
                        # an absent engagement block reads as zero reach, which
                        # systematically penalizes reddit and snapchat for a
                        # collection gap rather than for their content.
                        "engagement_available": bool(engagement) and spec.has_engagement_signal,
                        "timestamp_is_estimated": spec.timestamp_is_estimated,
                        "timestamp_precision": spec.timestamp_precision,
                    }
                    content[(table, row["pk"])] = entry
    finally:
        conn.close()
    return content


def expand_truncated(evidence_items: list[dict], text_cap: int = RETRIEVAL.evidence_text_cap,
                      ) -> list[dict]:
    """Re-fetches full (untruncated) text for final, already-selected evidence
    items whose text was cut before reaching here.

    The cut happens in `tools/platform_tools.py::_trim_evidence`, run *inside* the
    same tool call that produces `evidence_items` - by the time evidence reaches
    this far downstream, the full text is not merely hidden, it's gone (never
    persisted past that point). So restoring it for the small number of items that
    survive final selection genuinely needs a DB round-trip, not a config change.

    Mutates and returns `evidence_items` in place. Only touches items where
    `len(text) >= text_cap` (the truncation tell); everything else is untouched.
    Cheap in practice - this runs on the ~10-30 final selected items, not the full
    candidate pool, and dispatches one grouped SELECT per platform table
    concurrently, same style as `_fetch_content` above.
    """
    candidates = [e for e in evidence_items if len(e.get("text") or "") >= text_cap]
    if not candidates:
        return evidence_items

    platform_to_table = {spec.platform: table for table, spec in PLATFORMS.items()}
    by_table: dict[str, list[str]] = defaultdict(list)
    for e in candidates:
        table = platform_to_table.get(e.get("platform"))
        if table:
            by_table[str(table)].append(str(e.get("pk")))

    def _fetch_full_text(table: str, pks: list[str]) -> dict[str, str]:
        spec = PLATFORMS[table]
        conn = get_connection()
        try:
            with dict_cursor(conn) as cur:
                cur.execute(
                    f"SELECT {spec.pk_col}::text AS pk, {spec.text_expr()} AS text "
                    f"FROM {table} WHERE {spec.pk_col}::text = ANY(%s)",
                    (pks,),
                )
                return {row["pk"]: row["text"] or "" for row in cur.fetchall()}
        finally:
            conn.close()

    # Runs on the SHARED retrieval pool rather than a private ThreadPoolExecutor.
    # `db.py`'s pool is ThreadedConnectionPool(maxconn=16) and its getconn() RAISES
    # when exhausted rather than waiting, so a private executor here (one worker per
    # table, up to 10) sat outside RETRIEVAL_FANOUT_WORKERS' ceiling and two
    # concurrent requests could exhaust the pool between them. Importing lazily to
    # avoid a circular import: pipeline imports this module at module scope.
    from social_media_service.modules.social.pipeline.retrieval_pipeline import fanout_map

    full_text_by_table: dict[str, dict[str, str]] = {}
    for table, result in fanout_map(_fetch_full_text, list(by_table.items())):
        if isinstance(result, Exception):
            logger.warning("full-text expansion failed for table %s: %s", table, result)
        else:
            full_text_by_table[table] = result

    for e in candidates:
        table = platform_to_table.get(e.get("platform"))
        full = full_text_by_table.get(str(table), {}).get(str(e.get("pk")))
        if full:
            e["text"] = full
    return evidence_items


def _author_bucket(table: str, author, pk: str) -> tuple:
    """Diversity key for the author cap.

    A blank/NULL author is *not* an author - it means "unknown". Every sampled reddit
    row has a NULL author, so bucketing them together would cap the whole platform at
    `max_per_author` results. Unknown-author rows therefore each get a unique bucket,
    keyed on their own pk.
    """
    if author is None or not str(author).strip():
        return (table, "__unknown_author__", pk)
    return (table, str(author))


def _apply_diversity(fused_hits: list[dict], content: dict,
                      max_per_author: int, max_per_platform: int) -> list[dict]:
    author_counts: dict[tuple, int] = defaultdict(int)
    platform_counts: dict[str, int] = defaultdict(int)
    kept = []
    for h in fused_hits:
        key = (h["table"], h["pk"])
        c = content.get(key)
        if c is None or not c["text"].strip():
            continue

        if platform_counts[h["table"]] >= max_per_platform:
            continue
        author_key = _author_bucket(h["table"], c["author"], h["pk"])
        if author_counts[author_key] >= max_per_author:
            continue

        author_counts[author_key] += 1
        platform_counts[h["table"]] += 1
        kept.append({**h, **c})
        if len(kept) >= CANDIDATE_POOL_SIZE:
            break
    return kept


def _platform_key(c: dict) -> str:
    """Bucket key for diversity accounting.

    Fused hits carry `table`; scored evidence items carry `platform`. Accept either so
    this works on both sides of the content fetch.
    """
    return c.get("table") or c.get("platform") or "?"


def _select_with_platform_quota(candidates: list[dict], top_n: int, quota: int) -> list[dict]:
    """Final selection with a HARD per-platform ceiling.

    This is what makes a cross-platform answer cross-platform. Without it, selection is
    pure `final_score` order, and a platform holding ~72% of the corpus wins nearly every
    slot on relevance mass alone - which is exactly the behaviour that prompted this
    change: a broad question answered almost entirely from one platform.

    The ceiling is `max(quota, ceil(top_n / platforms_present))`, not a flat `quota`:

    * When many platforms returned evidence, that resolves to `quota` and every platform
      gets its share - the intended case (9-10 platforms x 3 ~= the 27-item budget).
    * When only two or three did, it scales up so the budget isn't left mostly unused.
      That means one platform CAN take a large share, but only in proportion to how few
      platforms actually had relevant content - which is a fair representation of the
      corpus, not the dominance bug.

    The ceiling is hard: there is deliberately no "fill the remaining budget from
    leftovers" pass. An earlier version had one, and it silently defeated the whole
    mechanism - with 3 platforms present and a 9-item budget, the dominant platform was
    capped at 3 by the quota pass and then handed 4 more slots by the fill, ending up with
    7 of 9. Leaving budget unused is the correct outcome when the evidence isn't there.

    Distinct from the `max_per_platform` cap applied while building the candidate pool:
    that one bounds what reaches the reranker (25 of ~100), this one bounds what reaches
    Synthesis. A pool-level cap cannot help when it exceeds `top_n`, which it did.
    """
    if quota <= 0 or not candidates:
        return candidates[:top_n]

    # Sorted defensively: callers sort first, but this function's contract is
    # score-ordered output and it's cheap to guarantee rather than assume.
    ordered = sorted(candidates, key=lambda c: c.get("final_score", 0.0), reverse=True)

    platforms_present = {_platform_key(c) for c in ordered}
    ceiling = max(quota, math.ceil(top_n / max(1, len(platforms_present))))

    per_platform: dict[str, int] = defaultdict(int)
    picked: list[dict] = []
    for c in ordered:
        if len(picked) >= top_n:
            break
        key = _platform_key(c)
        if per_platform[key] >= ceiling:
            continue
        per_platform[key] += 1
        picked.append(c)
    return picked


def _seed_relevance_from_rrf(candidates: list[dict]) -> None:
    """Every candidate gets a normalized RRF score as its baseline relevance.

    `rrf_score` isn't bounded to [0,1] like a reranker's relevance_score, so it is
    normalized by the pool's own max to blend sensibly with the recency factor.
    This runs unconditionally - it is what a rerank miss falls back to.
    """
    max_rrf = max((c.get("rrf_score", 0.0) for c in candidates), default=1.0) or 1.0
    for c in candidates:
        c["relevance_score"] = c.get("rrf_score", 0.0) / max_rrf
        c["rerank_applied"] = False


def _rerank_with_backoff(query: str, candidates: list[dict]) -> list[dict]:
    """Rerank `candidates`, halving the per-document cap if the batch is rejected
    for exceeding the model's context window.

    vLLM rejects the ENTIRE batch with a 400 when any single document exceeds
    `max_model_len` (512 tokens for bge-reranker-large), so without this one
    pathological document costs the whole query its reranking - and reranking is
    the only stage that scores absolute relevance. `RERANK_TEXT_CAP` is sized off
    the worst density measured in this corpus, but token density is data-dependent
    (a pure-emoji or CJK post can be ~1 char/token), so a static cap cannot be
    proven sufficient for rows nobody has seen yet.

    Retrying on a shrunken cap is deliberate over per-document token counting: the
    tokenizer lives on the server, so counting locally would mean either shipping a
    second copy of it or a round trip per document. Two extra round trips at worst
    is cheaper, and truncating a long document costs little - the reranker only
    needs enough text to judge topical relevance, not the whole post.

    The retry CLAMPS rather than merely halving. Halving alone converges too slowly
    from a misconfigured cap (from 20000 it lands at 5000 after two retries, still
    ~10x over the window, and gives up having achieved nothing), so each retry
    takes `min(cap // 2, ...)` against a known-safe ceiling: attempt 2 is
    <= _RERANK_FALLBACK_CAP, attempt 3 is <= _RERANK_MIN_CAP. 200 chars is under 512
    tokens even at 1 char/token, so the final attempt is safe by construction for
    any script.

    Returns [] if reranking cannot be made to work, which leaves every candidate on
    its RRF-seeded relevance (see `_seed_relevance_from_rrf`).
    """
    cap = RERANK_TEXT_CAP
    for attempt in range(3):
        texts = [c["text"][:cap] for c in candidates]
        try:
            return rerank(query, texts)
        except Exception as e:  # noqa: BLE001 - degrade to RRF ordering, don't fail the query
            over_limit = "maximum context length" in str(e)
            if over_limit and attempt < 2:
                ceiling = _RERANK_FALLBACK_CAP if attempt == 0 else _RERANK_MIN_CAP
                cap = max(_RERANK_MIN_CAP, min(cap // 2, ceiling))
                logger.warning(
                    "rerank batch exceeded the model context window; retrying with "
                    "per-document cap %d (attempt %d of 3)", cap, attempt + 2,
                )
                continue
            logger.warning("rerank failed, falling back to RRF ordering: %s", e)
            return []
    return []


def build_evidence_pack(fused_hits: list[dict], query: str, top_n: int = 20,
                         max_per_author: int = DEFAULT_MAX_PER_AUTHOR,
                         max_per_platform: int = DEFAULT_MAX_PER_PLATFORM,
                         use_reranker: bool = True,
                         per_platform_quota: int | None = None) -> list[dict]:
    """`per_platform_quota` caps how many items any one platform contributes to the
    returned pack. Pass it for cross-platform searches; leave it None for a
    single-platform search, where a quota would be meaningless.

    `fused_hits` MUST be in descending `rrf_score` order, because `_apply_diversity`
    walks it and stops at CANDIDATE_POOL_SIZE - an unordered list silently keeps the wrong
    candidates rather than raising. It is re-sorted here rather than trusted: a caller that
    concatenates several `fuse_rrf` outputs produces a list whose slices are each sorted
    but whose whole is not, which is easy to do and impossible to notice from the output.
    Sorting a few hundred dicts is nothing against the rerank HTTP call that follows.
    """
    fused_hits = sorted(fused_hits, key=lambda h: h.get("rrf_score", 0.0), reverse=True)
    content = _fetch_content(fused_hits)
    candidates = _apply_diversity(fused_hits, content, max_per_author, max_per_platform)

    if not candidates:
        return []

    _seed_relevance_from_rrf(candidates)

    if use_reranker:
        rr = _rerank_with_backoff(query, candidates)
        if rr and len(rr) < len(candidates):
            # Loud because it silently halves effective relevance quality: the
            # unscored remainder keeps only its RRF baseline.
            logger.warning(
                "rerank returned %d scores for %d documents - %d candidates keep their "
                "RRF baseline score", len(rr), len(candidates), len(candidates) - len(rr),
            )
        for r in rr:
            idx = r["index"]
            if 0 <= idx < len(candidates):
                candidates[idx]["relevance_score"] = r["relevance_score"]
                candidates[idx]["rerank_applied"] = True

    for c in candidates:
        recency = _recency_factor(c.get("timestamp"))
        c["recency_score"] = round(recency, 4)
        c["final_score"] = round(
            (1 - RECENCY_WEIGHT) * c.get("relevance_score", 0.0) + RECENCY_WEIGHT * recency, 4
        )

    candidates.sort(key=lambda c: c["final_score"], reverse=True)

    if per_platform_quota:
        top = _select_with_platform_quota(candidates, top_n, per_platform_quota)
    else:
        top = candidates[:top_n]

    for i, c in enumerate(top, start=1):
        c["evidence_rank"] = i
    return top
