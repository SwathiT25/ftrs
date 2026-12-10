"""Core scraping logic: paginated calls to the EnsembleData TikTok
Keyword Search endpoint, appending flattened rows + raw JSON to shared,
deduplicated combined output files (both JSON Lines) across all keywords
and runs."""

import json
import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

import httpx
from ensembledata.api import EDClient, EDError

from src.flatten import flatten_posts, get_post_id

logger = logging.getLogger("tiktok_scraper.scraper")

SLEEP_BETWEEN_CALLS_SECONDS = 1.5

# A transient network error (connection timeout, DNS hiccup, etc. -
# httpx.TransportError and its subclasses) gets this many extra attempts,
# spaced this far apart, before it's treated as a real failure. EDError
# (quota, auth, a genuine API rejection) is never retried - it's often
# not transient, so retrying would just waste time hitting the same wall.
NETWORK_ERROR_RETRY_LIMIT = 2
NETWORK_ERROR_RETRY_DELAY_SECONDS = 3


def _keyword_search_with_retry(
    client: EDClient,
    keyword_id: int,
    call_number: int,
    pipeline_logger,
    **keyword_search_kwargs,
):
    """Call client.tiktok.keyword_search(**keyword_search_kwargs), retrying
    a transient network error (httpx.TransportError - connection timeouts,
    DNS hiccups, etc.) up to NETWORK_ERROR_RETRY_LIMIT extra times with a
    short delay between attempts. Once attempts are exhausted, the last
    error is re-raised exactly as an unretried call would raise it -
    callers don't need to know a retry ever happened. EDError and any
    other exception type are never retried; they propagate on the first
    attempt, unchanged from before this function existed.

    pipeline_logger is untyped here (not TikTokPipelineRunLogger) so this
    module never needs to import it -- see TikTokPipelineRunLogger.py's own
    docstring for why (avoids a fragile import-order dependency on
    src/main.py's sys.path insert having already run).
    """
    attempt = 0
    while True:
        attempt += 1
        pipeline_logger.increment_api_requests()
        try:
            return client.tiktok.keyword_search(**keyword_search_kwargs)
        except httpx.TransportError as exc:
            if attempt > NETWORK_ERROR_RETRY_LIMIT:
                raise
            logger.warning(
                "Keyword id=%s: transient network error on call #%d (attempt %d/%d): "
                "%s - retrying in %ds",
                keyword_id, call_number, attempt, NETWORK_ERROR_RETRY_LIMIT + 1,
                exc, NETWORK_ERROR_RETRY_DELAY_SECONDS,
            )
            pipeline_logger.warning(f"Transient network error on call #{call_number}: {exc}")
            time.sleep(NETWORK_ERROR_RETRY_DELAY_SECONDS)


def scrape_keyword(
    client: EDClient,
    keyword_id: int,
    keyword: str,
    outdir: str,
    period: str,
    sorting: str,
    country: str,
    match_exactly: bool,
    get_author_stats: bool,
    max_posts: int,
    seen_ids: Set[str],
    pipeline_logger,
) -> int:
    """Scrape a single keyword by paginating keyword_search until
    max_posts is reached or nextCursor is absent. Appends newly-seen posts
    (deduplicated by post_id) to the shared combined output files in
    outdir. Returns the number of new, non-duplicate posts saved.

    seen_ids is the shared, in-memory dedup set for the whole run - built
    once by the caller (main.py) instead of re-reading the combined posts
    file from disk for every keyword. This function (via _save_results)
    adds each newly-saved post_id into it in place, so the next keyword
    in the same run sees it immediately without any extra file read.

    EDError and unexpected exceptions are caught, logged with traceback,
    and cause this keyword's scrape to stop early (returning whatever was
    collected so far) rather than crashing the whole run - EXCEPT an
    EDError on this keyword's very first call (nothing fetched at all),
    which is re-raised instead of swallowed. That specific case is the
    signal main.py uses to detect a systemic API problem (e.g. an
    expired/invalid subscription) rather than an ordinary per-keyword
    issue, since it means every keyword touched afterward would fail the
    same way.

    pipeline_logger is untyped here for the same reason as in
    _keyword_search_with_retry() above.
    """
    logger.info("Processing keyword id=%s keyword=%r", keyword_id, keyword)

    if get_author_stats:
        logger.warning(
            "get_author_stats=True for keyword id=%s: unit cost per call is "
            "(1 + posts_returned) instead of the flat per-call cost",
            keyword_id,
        )
        pipeline_logger.warning(
            "get_author_stats=True: unit cost per call is (1 + posts_returned)"
        )

    all_raw_posts: List[Dict[str, Any]] = []
    cursor: Optional[int] = 0
    call_number = 0

    while True:
        if len(all_raw_posts) >= max_posts:
            logger.info(
                "Keyword id=%s: reached max_posts=%d, stopping pagination",
                keyword_id, max_posts,
            )
            break

        call_number += 1
        logger.debug(
            "Keyword id=%s: call #%d with cursor=%s", keyword_id, call_number, cursor
        )

        try:
            result = _keyword_search_with_retry(
                client=client,
                keyword_id=keyword_id,
                call_number=call_number,
                pipeline_logger=pipeline_logger,
                keyword=keyword,
                cursor=cursor,
                period=period,
                sorting=sorting,
                country=country,
                match_exactly=match_exactly,
                get_author_stats=get_author_stats,
            )
        except EDError as exc:
            logger.error(
                "EDError while scraping keyword id=%s (%r) on call #%d: %s",
                keyword_id, keyword, call_number, exc, exc_info=True,
            )
            if call_number == 1:
                # Nothing was fetched for this keyword at all - re-raise so
                # main.py can detect repeated first-call EDErrors as a
                # systemic problem instead of retrying per-keyword forever.
                raise
            break
        except Exception:
            logger.exception(
                "Unexpected error while scraping keyword id=%s (%r) on call #%d",
                keyword_id, keyword, call_number,
            )
            break

        posts = (result.data or {}).get("data") or []
        logger.info(
            "Keyword id=%s: call #%d returned %d posts (cursor was %s)",
            keyword_id, call_number, len(posts), cursor,
        )

        all_raw_posts.extend(posts)

        next_cursor = (result.data or {}).get("nextCursor")
        if next_cursor is None:
            logger.info(
                "Keyword id=%s: no nextCursor returned, pagination complete "
                "after %d call(s)", keyword_id, call_number,
            )
            break

        logger.debug(
            "Keyword id=%s: cursor progressing from %s to %s",
            keyword_id, cursor, next_cursor,
        )
        cursor = next_cursor

        time.sleep(SLEEP_BETWEEN_CALLS_SECONDS)

    if len(all_raw_posts) > max_posts:
        all_raw_posts = all_raw_posts[:max_posts]

    logger.info(
        "Keyword id=%s (%r): fetched %d post(s) from the API this run",
        keyword_id, keyword, len(all_raw_posts),
    )

    saved_count = _save_results(outdir, keyword_id, keyword, all_raw_posts, seen_ids, pipeline_logger)

    logger.info(
        "Keyword id=%s (%r): finished with %d new (non-duplicate) post(s) saved",
        keyword_id, keyword, saved_count,
    )
    return saved_count


def get_posts_path(outdir: str) -> Path:
    """The single shared path for the combined flattened-posts JSONL,
    given an outdir. Centralized here so main.py (which needs it to
    build the dedup set once per run) and _save_results() (which needs
    it to write) always agree on the same file."""
    return Path(outdir) / "all_posts.jsonl"


def load_existing_post_ids(posts_path: Path) -> Set[str]:
    """Read the post_id field already saved in the combined posts JSONL
    (if it exists), so new posts can be deduplicated against everything
    saved so far across every keyword and every previous run. A single
    malformed line is skipped (logged) rather than aborting the read."""
    if not posts_path.is_file():
        return set()

    seen: Set[str] = set()
    try:
        with open(posts_path, encoding="utf-8") as f:
            for line_number, line in enumerate(f, start=1):
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    logger.warning(
                        "Skipping malformed JSON line %d in %s while loading dedup set",
                        line_number, posts_path,
                    )
                    continue
                post_id = row.get("post_id")
                if post_id is not None:
                    seen.add(str(post_id))
    except OSError:
        logger.exception(
            "Could not read existing post_id values from %s; treating dedup set as empty",
            posts_path,
        )
        return set()

    return seen


def _save_results(
    outdir: str,
    keyword_id: int,
    keyword: str,
    raw_posts: List[Dict[str, Any]],
    seen_ids: Set[str],
    pipeline_logger,
) -> int:
    """Append this keyword's newly fetched posts to the combined output
    files (outdir/all_posts.jsonl, outdir/all_raw.jsonl), skipping any
    post whose post_id is already in seen_ids - the shared, in-run dedup
    set built once by main.py (covering this keyword, other keywords
    processed earlier in this run, and every earlier run). New post_ids
    are added into seen_ids in place. Returns the number of new posts
    saved.
    """
    out_path = Path(outdir)
    out_path.mkdir(parents=True, exist_ok=True)

    posts_path = get_posts_path(outdir)
    raw_path = out_path / "all_raw.jsonl"

    new_raw_posts: List[Dict[str, Any]] = []
    for raw_post in raw_posts:
        post_id = get_post_id(raw_post)
        if post_id is not None and post_id in seen_ids:
            continue
        if post_id is not None:
            seen_ids.add(post_id)
        new_raw_posts.append(raw_post)

    skipped = len(raw_posts) - len(new_raw_posts)
    if skipped:
        logger.info(
            "Keyword id=%s: skipped %d duplicate post(s) already saved in %s",
            keyword_id, skipped, posts_path,
        )
        pipeline_logger.increment_duplicates(skipped)

    if not new_raw_posts:
        logger.info("Keyword id=%s: no new (non-duplicate) posts to save", keyword_id)
        return 0

    collected_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    rows = flatten_posts(new_raw_posts, keyword_id=keyword_id, keyword=keyword, collected_at=collected_at)
    with open(posts_path, "a", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False))
            f.write("\n")
    logger.info("Keyword id=%s: appended %d new row(s) to %s", keyword_id, len(rows), posts_path)

    with open(raw_path, "a", encoding="utf-8") as f:
        for raw_post in new_raw_posts:
            line = {
                "keyword_id": keyword_id,
                "keyword": keyword,
                "post_id": get_post_id(raw_post),
                "raw": raw_post,
            }
            f.write(json.dumps(line, ensure_ascii=False))
            f.write("\n")
    logger.info(
        "Keyword id=%s: appended %d new raw post(s) to %s", keyword_id, len(new_raw_posts), raw_path
    )

    return len(new_raw_posts)
