from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone

from . import storage
from .client import ChirpWireClient, ChirpWireError
from .config import HashtagConfig, PAGE_SIZE
from .parser import ParsedPost, parse_search_html

logger = logging.getLogger("chirpwire.collector")

# Relative-time text only gives whole-unit precision (see plan.md), so the
# lookback cutoff gets a safety margin rather than being treated as exact.
LOOKBACK_SAFETY_MARGIN_HOURS = 1.0


def collect_hashtag(
    client: ChirpWireClient, cfg: HashtagConfig, existing_keys: set[tuple[str, str]]
) -> dict:
    started = time.monotonic()
    run_started_at = datetime.now(timezone.utc)
    cutoff = run_started_at - timedelta(hours=cfg.lookback_hours + LOOKBACK_SAFETY_MARGIN_HOURS)

    result = {
        "id": cfg.id,
        "tag": cfg.tag,
        "fetched": 0,
        "written": 0,
        "duplicates": 0,
        "pages": 0,
        "error": None,
        "duration_s": 0.0,
        "stop_reason": None,
    }

    had_prior_data = storage.has_prior_data(cfg.tag, existing_keys)
    collected: list[ParsedPost] = []
    stop_reason: str | None = None
    unparseable_time_seen = False

    try:
        html = client.search(cfg.tag)
        page = 1
        offset = PAGE_SIZE

        while html is not None:
            posts = parse_search_html(html, fetched_at=datetime.now(timezone.utc))
            result["fetched"] += len(posts)
            result["pages"] = page

            stop = False
            for post in posts:
                if post.estimated_time_utc is not None:
                    post_dt = datetime.fromisoformat(post.estimated_time_utc)
                    if post_dt < cutoff:
                        stop = True
                        break
                elif not unparseable_time_seen:
                    # Not an error - we keep the post either way - but this
                    # means the lookback filter can't apply to it, and silent
                    # drift here (e.g. ChirpWire changing its relative-time
                    # phrasing) would otherwise be invisible. One warning per
                    # hashtag per run is enough to surface it operationally.
                    unparseable_time_seen = True
                    logger.warning(
                        "Hashtag '%s': post %s has an unparseable relative-time "
                        "string (%r) - it will bypass the lookback filter.",
                        cfg.tag, post.post_id, post.relative_time_text,
                        extra={"hashtag": cfg.tag},
                    )
                collected.append(post)

            if stop:
                stop_reason = "lookback_cutoff"
                break
            if len(posts) < PAGE_SIZE:
                stop_reason = "end_of_results"
                break
            if page >= cfg.max_pages:
                stop_reason = "max_pages_reached"
                break

            page += 1
            html = client.load_more(cfg.tag, offset)
            offset += PAGE_SIZE

        if stop_reason is None:
            # Loop exited because client.search()/load_more() returned None
            # directly (the API's "genuinely zero results" signal) rather
            # than via one of the explicit breaks above.
            stop_reason = "end_of_results"

    except ChirpWireError as exc:
        result["error"] = str(exc)
        stop_reason = "error"
        logger.error("Hashtag '%s' failed after retries: %s", cfg.tag, exc, extra={"hashtag": cfg.tag})
    except Exception as exc:
        # Anything not already a known API/network failure (ChirpWireError) -
        # e.g. an unanticipated parser bug. Caught here too so one hashtag's
        # unexpected error can never take down the rest of the run; logged
        # more loudly (with a traceback) than the expected-failure case above
        # since this represents a bug, not a known failure mode.
        result["error"] = str(exc)
        stop_reason = "unexpected_error"
        logger.error(
            "Hashtag '%s' failed with an unexpected error (not a known API/network "
            "failure - likely a bug): %s",
            cfg.tag, exc, exc_info=True, extra={"hashtag": cfg.tag},
        )

    result["stop_reason"] = stop_reason
    result["written"], result["duplicates"] = storage.append_posts(
        cfg.tag, collected, run_started_at, existing_keys
    )
    result["duration_s"] = round(time.monotonic() - started, 2)

    if result["error"]:
        pass  # already logged with full detail above
    elif result["fetched"] == 0 and had_prior_data:
        logger.warning(
            "Hashtag '%s' (id=%s) returned 0 items this run despite having prior "
            "collected data - could mean the topic has gone quiet, or requests are "
            "being blocked/filtered. Investigate if this repeats. stop_reason=%s",
            cfg.tag, cfg.id, result["stop_reason"],
            extra={"hashtag": cfg.tag},
        )
    elif result["fetched"] == 0:
        logger.info(
            "Hashtag '%s' (id=%s) returned 0 items (no prior data on file either). stop_reason=%s",
            cfg.tag, cfg.id, result["stop_reason"],
        )
    else:
        logger.info(
            "Hashtag '%s' (id=%s): fetched=%d new=%d duplicates=%d pages=%d duration=%.2fs stop_reason=%s",
            cfg.tag, cfg.id, result["fetched"], result["written"], result["duplicates"],
            result["pages"], result["duration_s"], result["stop_reason"],
        )

    return result


def run_all(client: ChirpWireClient, hashtags: list[HashtagConfig]) -> list[dict]:
    # Loaded once for the whole run (not once per hashtag) - append_posts()
    # mutates this set in place as it writes, so later hashtags in the same
    # run see earlier hashtags' new keys without re-reading output.jsonl.
    existing_keys = storage.load_existing_keys()
    return [collect_hashtag(client, cfg, existing_keys) for cfg in hashtags]
