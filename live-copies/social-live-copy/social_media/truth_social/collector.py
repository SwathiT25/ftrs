"""
collector.py
-------------
Single collector covering both legs:
  --mode live    truthbrush keyword search, routed through Cloudflare WARP
  --mode rss     trumps-truth RSS archive (trumpstruth.org), direct connection
  --mode hybrid  both, merged (default)

WARP is scoped ONLY around the live/truthbrush calls via warp_proxy_scope()
below -- it temporarily sets HTTP(S)_PROXY env vars for that block only and
restores them after, so the RSS leg (even inside the same hybrid run)
never gets routed through the proxy. RSS never needed WARP in the first
place, and routing it through a shared/rate-limited proxy IP only adds
risk for no benefit.

Both legs write into the same output/<topic>/posts.json structure and the
same logs/audit_trail.jsonl, via common.py. Output is now flushed
incrementally (per topic for the live leg, per leg for RSS) rather than
only once at the very end of the run -- see run_collection() -- so a crash
partway through no longer loses everything that was already scraped.

Usage:
    pip install -r requirements.txt
    cp .env.example .env
    python collector.py --mode hybrid

Env vars (.env):
    TRUTHSOCIAL_TOKEN         preferred -- session token, skips login/auth_id flow
    TRUTHSOCIAL_USERNAME      fallback if no token
    TRUTHSOCIAL_PASSWORD      fallback if no token
    WARP_PROXY_URL            default: socks5h://127.0.0.1:1080 (or socks5h://warp:1080 in docker)
    TRUMPS_TRUTH_RSS_URL      default: https://trumpstruth.org/rss

    Tuning knobs (all optional, defaults shown -- see §2.8 of the code
    review this file addresses; these used to be hardcoded constants):
    PAGE_LIMIT                default: 40
    MAX_PAGES_PER_VARIANT     default: 5
    SLEEP_BETWEEN_PAGES       default: 2.5 (seconds)
    SLEEP_BETWEEN_VARIANTS    default: 4 (seconds)
    CIRCUIT_BREAKER_THRESHOLD default: 6 (consecutive failed variants before
                               the live leg aborts early instead of grinding
                               through the full keyword list -- see §1.2)
    DATA_RETENTION_KEEP       default: 20 (how many timestamped dump files
                               to keep in data/ and logs/run_summary_*.json)
"""

import argparse
import contextlib
import html as html_module
import json
import logging
import os
import time
from datetime import datetime, timezone
from html.parser import HTMLParser
from logging.handlers import RotatingFileHandler
from pathlib import Path

from dotenv import load_dotenv
from truthbrush import Api

from common import (
    audit,
    classify_topics,
    make_post_record,
    prune_old_files,
    score_post,
    write_topic_outputs,
    atomic_write_json,
)
from utils.TruthSocialPipelineLogger import TruthSocialPipelineLogger
from utils.truthsocial_db_insert import insert_all

# monitor_targets (PostgreSQL). The social_media root is APPENDED (never
# inserted first) so this folder's own common.py / utils package keep priority.
import sys
_SM_ROOT = str(Path(__file__).resolve().parents[1])
if _SM_ROOT not in sys.path:
    sys.path.append(_SM_ROOT)
from target_store import load_target_rows

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
LOG_DIR = BASE_DIR / "logs"
CONFIG_PATH = BASE_DIR / "config" / "keywords.json"

DATA_DIR.mkdir(exist_ok=True)
LOG_DIR.mkdir(exist_ok=True)

# --------------------------------------------------------------------------
# Logging -- configure a NAMED logger only, never the root logger via
# logging.basicConfig() at import time. Fix for §4: if this module is ever
# imported (rather than run as __main__) -- e.g. from a scheduler, or the
# "wiring into the existing pipeline" pattern the README describes -- it
# used to hijack the importing process's root logger and duplicate handlers
# on repeated imports. configure_logging() is only called from the
# `if __name__ == "__main__":` block below.
# --------------------------------------------------------------------------
logger = logging.getLogger("truth_social_collector")
logger.setLevel(logging.INFO)


def configure_logging():
    if logger.handlers:
        return  # already configured (e.g. re-entrant call) -- don't duplicate
    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)

    # Rotating instead of a plain FileHandler (§3.2): collector.log no
    # longer grows without bound across scheduled runs.
    file_handler = RotatingFileHandler(
        LOG_DIR / "collector.log", maxBytes=10_000_000, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)

    logger.addHandler(stream_handler)
    logger.addHandler(file_handler)
    logger.propagate = False


def _attach_central_handler(plog):
    """Mirror this module's logger (propagate=False under __main__) into the
    central run log. No-op if the central bridge is unavailable."""
    try:
        central = plog.__dict__.get("_central")
        if central is None:
            return None
        handler = central.logging_handler()
        logger.addHandler(handler)
        return handler
    except Exception:
        return None


def _detach_central_handler(handler):
    if handler is not None:
        try:
            logger.removeHandler(handler)
        except Exception:
            pass


# Tuning knobs -- Truth Social bans aggressively, so defaults are
# conservative. Now env-overridable (§2.8) instead of requiring a code edit
# to react to a block.
PAGE_LIMIT = int(os.getenv("PAGE_LIMIT", 40))
MAX_PAGES_PER_VARIANT = int(os.getenv("MAX_PAGES_PER_VARIANT", 5))
SLEEP_BETWEEN_PAGES = float(os.getenv("SLEEP_BETWEEN_PAGES", 2.5))
SLEEP_BETWEEN_VARIANTS = float(os.getenv("SLEEP_BETWEEN_VARIANTS", 4))
SEARCH_TOTAL_LIMIT = PAGE_LIMIT * MAX_PAGES_PER_VARIANT

# §1.2: consecutive failed variants (Cloudflare-challenge or otherwise)
# before the live leg aborts early instead of exhausting the full keyword
# list at full sleep cost.
CIRCUIT_BREAKER_THRESHOLD = int(os.getenv("CIRCUIT_BREAKER_THRESHOLD", 6))
TOPICS_PER_RUN = int(os.getenv("TRUTHSOCIAL_TOPICS_PER_RUN", 4))
TOPIC_BATCH_STATE_FILE = DATA_DIR / "topic_batch_state.json"

# §3.2: how many timestamped dump/summary files to retain.
DATA_RETENTION_KEEP = int(os.getenv("DATA_RETENTION_KEEP", 20))

WARP_PROXY_URL = os.getenv("WARP_PROXY_URL", "socks5h://127.0.0.1:1080")
TRUMPS_TRUTH_RSS_URL = os.getenv("TRUMPS_TRUTH_RSS_URL", "https://trumpstruth.org/rss")


class CircuitBreakerTripped(Exception):
    """Raised when too many consecutive live-search variants have failed,
    almost always meaning the run is systemically blocked (Cloudflare
    challenge, IP ban, revoked token) rather than hitting normal per-variant
    noise. Aborts the live leg early instead of burning the full sleep
    schedule across every remaining keyword variant for a run that's
    already dead. See §1.2 / §3.1 of the code review."""


# --------------------------------------------------------------------------
# Config loading + validation (§2.1, §2.2)
# --------------------------------------------------------------------------
def load_keyword_map(path: Path = CONFIG_PATH) -> dict:
    """Loads the topic -> [variants] map from public.monitor_targets
    (platform 'truthsocial', type 'keyword', group_name = topic). `path` is kept
    for signature compatibility and ignored; there is no file fallback."""
    keyword_map = {}
    for row in load_target_rows("truthsocial", "keyword"):
        keyword_map.setdefault(row["group_name"] or "general", []).append(row["value"])

    _validate_keyword_map(keyword_map)
    return keyword_map


def _validate_keyword_map(keyword_map: dict):
    """Fails clearly at startup instead of deep inside search_variant's loop
    with a confusing error, and warns (rather than silently proceeding) on
    empty variant lists."""
    problems = []
    empty_topics = []
    for topic, variants in keyword_map.items():
        if not isinstance(variants, list) or not all(isinstance(v, str) for v in variants):
            problems.append(
                f'topic "{topic}" must map to a list of strings, got: {variants!r}'
            )
        elif not variants:
            empty_topics.append(topic)

    if problems:
        raise ValueError(
            "truthsocial keyword targets failed validation:\n  - " + "\n  - ".join(problems)
        )
    if empty_topics:
        logger.warning(f"topics with empty variant lists (will never match anything): {empty_topics}")


# --------------------------------------------------------------------------
# HTML handling (§2.3) -- real entity unescaping plus a proper tag-stripping
# parser instead of hand-rolled regex, which was leaving mojibake
# (unescaped/mis-decoded entities like "Soros&apos;" or curly-quote
# replacement chars) in text_plain.
# --------------------------------------------------------------------------
class _TagStripper(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "br":
            self.parts.append("\n")
        elif tag.lower() in ("p", "div"):
            if self.parts and not self.parts[-1].endswith("\n"):
                self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)

    def get_text(self):
        return "".join(self.parts)


def strip_html(raw_html: str) -> str:
    if not raw_html:
        return ""
    parser = _TagStripper()
    try:
        parser.feed(raw_html)
        parser.close()
        text = parser.get_text()
    except Exception:
        # Malformed markup the parser can't recover from -- fall back to
        # unescaping the raw string as-is rather than raising.
        text = raw_html
    return html_module.unescape(text).strip()


# --------------------------------------------------------------------------
# WARP proxy scope -- wraps ONLY the live-search leg below
# --------------------------------------------------------------------------
@contextlib.contextmanager
def warp_proxy_scope(enabled: bool = True):
    if not enabled:
        yield
        return

    keys = ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"]
    previous = {k: os.environ.get(k) for k in keys}
    for k in keys:
        os.environ[k] = WARP_PROXY_URL

    logger.info(f"WARP proxy scope ON -> {WARP_PROXY_URL}")
    audit("warp_proxy_on", proxy=WARP_PROXY_URL)
    try:
        yield
    finally:
        for k, v in previous.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        logger.info("WARP proxy scope OFF")
        audit("warp_proxy_off")


# --------------------------------------------------------------------------
# LEG 1 -- live keyword search via truthbrush
# --------------------------------------------------------------------------
def get_api() -> Api:
    """
    Auth priority:
      1. TRUTHSOCIAL_TOKEN -- skips password login / get_auth_id() entirely.
      2. TRUTHSOCIAL_USERNAME / PASSWORD -- single attempt only, no retries.

    If auth_id is still None after one attempt, stop the whole run
    immediately rather than let collect_topic_live() hammer a broken
    login once per topic/variant.
    """
    token = os.getenv("TRUTHSOCIAL_TOKEN")

    if token:
        logger.info("TRUTHSOCIAL_TOKEN found -- authenticating with session token.")
        api = Api(token=token)
    else:
        username = os.getenv("TRUTHSOCIAL_USERNAME")
        password = os.getenv("TRUTHSOCIAL_PASSWORD")
        if not username or not password:
            raise EnvironmentError(
                "Set TRUTHSOCIAL_TOKEN, or TRUTHSOCIAL_USERNAME and "
                "TRUTHSOCIAL_PASSWORD, in .env."
            )
        logger.info("No TRUTHSOCIAL_TOKEN set -- attempting username/password login (single attempt).")
        api = Api(username=username, password=password)

    if not getattr(api, "auth_id", None):
        logger.error(
            "Authentication failed: auth_id is None after one attempt. "
            "Likely Cloudflare blocking the login endpoint. Stopping before "
            "any topics are attempted.\n"
            "Next steps:\n"
            "  1. Extract a fresh browser session token and set TRUTHSOCIAL_TOKEN, or\n"
            "  2. Re-run with --mode rss only while you sort out live auth."
        )
        raise RuntimeError("Truth Social authentication failed (auth_id is None). Aborting.")

    logger.info(f"Authenticated successfully (auth_id={api.auth_id}).")
    return api


def normalize_status(raw: dict, topic: str, variant: str) -> dict:
    media = []
    for att in raw.get("media_attachments", []) or []:
        meta = att.get("meta", {}) or {}
        media.append({
            "type": att.get("type"),
            "url": att.get("url"),
            "preview_url": att.get("preview_url"),
            "duration": meta.get("original", {}).get("duration"),
            "width": meta.get("original", {}).get("width"),
            "height": meta.get("original", {}).get("height"),
        })

    account = raw.get("account", {}) or {}
    text_plain = strip_html(raw.get("content", ""))

    return make_post_record(
        post_id=raw.get("id"),
        author_handle=account.get("username"),
        author_display_name=account.get("display_name"),
        author_id=account.get("id"),
        created_at=raw.get("created_at"),
        text_html=raw.get("content"),
        text_plain=text_plain,
        url=raw.get("url"),
        topic=topic,
        matched_variant=variant,
        topic_score=score_post(text_plain, [variant]),
        media=media,
        engagement={
            "replies": raw.get("replies_count", 0),
            "reblogs": raw.get("reblogs_count", 0),
            "favourites": raw.get("favourites_count", 0),
        },
        source="truthbrush",
    )


def _short_err(err: Exception, max_len: int = 300) -> str:
    msg = " ".join(str(err).split())
    lower = msg.lower()
    if any(tag in lower for tag in ("<!doctype", "<html", "<head", "<body", "<script")):
        is_cf = any(k in lower for k in ("cloudflare", "cf-ray", "attention required", "just a moment"))
        return f"{type(err).__name__}: HTML response omitted (cloudflare={is_cf}, len={len(msg)})"
    if len(msg) > max_len:
        return f"{type(err).__name__}: {msg[:max_len]}...(truncated)"
    return f"{type(err).__name__}: {msg}" if msg else type(err).__name__


def _is_cloudflare_error(err: Exception) -> bool:
    lower = str(err).lower()
    return "cloudflare" in lower or "cf-ray" in lower or "just a moment" in lower


def _select_live_topic_batch(keyword_map: dict):
    """Rotate through topics N at a time across cycles so live runs stay well within timeouts."""
    topics = list(keyword_map.keys())
    total = len(topics)
    if TOPICS_PER_RUN <= 0 or total <= TOPICS_PER_RUN:
        return keyword_map, 0, total

    offset = 0
    try:
        state = json.loads(TOPIC_BATCH_STATE_FILE.read_text(encoding="utf-8"))
        if isinstance(state, dict):
            offset = int(state.get("offset", 0)) % total
    except Exception:
        offset = 0

    selected = {}
    for i in range(TOPICS_PER_RUN):
        t = topics[(offset + i) % total]
        selected[t] = keyword_map[t]
    return selected, offset, total


def _advance_topic_batch_cursor(offset: int, count: int, total: int) -> None:
    if TOPICS_PER_RUN <= 0 or total <= TOPICS_PER_RUN or count <= 0:
        return
    next_offset = (offset + count) % total
    try:
        atomic_write_json(TOPIC_BATCH_STATE_FILE, {
            "offset": next_offset,
            "total_topics": total,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }, indent=2)
    except Exception as exc:
        logger.warning(f"Failed to persist topic batch cursor: {_short_err(exc)}")


def search_variant(api: Api, variant: str, topic: str):
    """truthbrush's Api.search() is a generator handling its own pagination
    internally -- `limit=` is the TOTAL desired across all pages, so do not
    loop pages/offset on top of it.

    Returns (results, error_occurred, cloudflare_suspected)."""
    results = []
    try:
        for resp in api.search(searchtype="statuses", query=variant, limit=SEARCH_TOTAL_LIMIT):
            statuses = (resp or {}).get("statuses", [])
            if not statuses:
                continue
            results.extend(normalize_status(s, topic, variant) for s in statuses)
            logger.info(f"  variant '{variant}': +{len(statuses)} posts")
    except Exception as e:
        short = _short_err(e)
        cf_suspected = _is_cloudflare_error(e)
        if isinstance(e, (AttributeError, KeyError, TypeError, ValueError)) and not cf_suspected:
            logger.exception(f"Search failed for '{variant}': {short}")
        else:
            logger.error(f"Search failed for '{variant}': {short}")
        audit("search_error", topic=topic, variant=variant, error=short,
              error_type=type(e).__name__, cloudflare_suspected=cf_suspected)
        return results, True, cf_suspected

    if not results:
        logger.info(f"  variant '{variant}': 0 results")
    return results, False, False


def collect_topic_live(api: Api, topic: str, variants: list, breaker_state: dict) -> list:
    """breaker_state is a dict shared across the whole live leg (not just
    this topic) with key 'consecutive_errors', since a systemic block
    (Cloudflare challenge, banned IP/account) isn't a per-topic thing --
    it affects every subsequent variant/topic the same way."""
    seen_ids = set()
    combined = []
    for variant in variants:
        logger.info(f"[live] Topic '{topic}' -> trying variant '{variant}'")
        variant_results, had_error, cf_suspected = search_variant(api, variant, topic)
        breaker_state["total_variants"] += 1

        if had_error:
            breaker_state["consecutive_errors"] += 1
            breaker_state["total_errors"] += 1
        else:
            breaker_state["consecutive_errors"] = 0

        new_count = 0
        for post in variant_results:
            if post["post_id"] not in seen_ids:
                seen_ids.add(post["post_id"])
                combined.append(post)
                new_count += 1
        logger.info(f"  '{variant}' contributed {new_count} new posts "
                    f"({len(variant_results) - new_count} duplicates skipped)")

        if breaker_state["consecutive_errors"] >= CIRCUIT_BREAKER_THRESHOLD:
            reason = (
                f"{breaker_state['consecutive_errors']} consecutive failed variants "
                f"(threshold={CIRCUIT_BREAKER_THRESHOLD})"
                + (" -- Cloudflare challenges suspected" if cf_suspected else "")
            )
            logger.error(f"Circuit breaker tripped: {reason}. Aborting live leg early.")
            audit("circuit_breaker_tripped", topic=topic, variant=variant, reason=reason)
            raise CircuitBreakerTripped(reason)

        time.sleep(SLEEP_BETWEEN_VARIANTS)
    return combined


def collect_live(keyword_map: dict, plog: TruthSocialPipelineLogger = None) -> tuple:
    """Returns (all_posts, error_count, total_variants_attempted, aborted_early: bool).

    Flushes write_topic_outputs() after EVERY topic (§1.1) instead of only
    once at the very end of the whole run, so a crash partway through no
    longer loses everything scraped so far. Also aborts the whole leg early
    (§1.2) if the circuit breaker trips, rather than grinding through every
    remaining topic/variant at full sleep cost against a connection that's
    already provably blocked (§3.1).

    plog is optional (TruthSocialPipelineLogger) -- when provided, per-topic
    rows_collected/rows_inserted/duplicates_skipped counters are updated as
    each topic is flushed to disk, so the truth_social_pipeline_runs DB row
    reflects real progress even if the run later aborts or crashes."""
    api = get_api()
    all_posts = []
    breaker_state = {"consecutive_errors": 0, "total_errors": 0, "total_variants": 0}
    aborted_early = False

    for topic, variants in keyword_map.items():
        if plog:
            plog.log_topic(topic)
        try:
            topic_results = collect_topic_live(api, topic, variants, breaker_state)
        except CircuitBreakerTripped as e:
            logger.error(f"Live leg aborted: {e}")
            audit("live_leg_aborted", reason=str(e), topics_completed=len(all_posts))
            if plog:
                plog.warning(f"Live leg aborted early: {e}")
            aborted_early = True
            break

        all_posts.extend(topic_results)
        audit("topic_complete", leg="live", topic=topic, count=len(topic_results))

        # Incremental persistence: this topic's posts hit disk now, not at
        # the end of the whole run.
        if topic_results:
            counts = write_topic_outputs(topic_results, logger=logger)
            if plog:
                plog.increment_rows_collected(len(topic_results))
                plog.increment_rows_inserted(counts["inserted"])
                plog.increment_duplicates(counts["duplicates"] + counts["skipped_missing_id"])

    return (
        all_posts,
        breaker_state["total_errors"],
        breaker_state["total_variants"],
        aborted_early,
    )


# --------------------------------------------------------------------------
# LEG 2 -- RSS archive (headless: plain HTTP GET, no browser, no proxy)
# --------------------------------------------------------------------------
def collect_rss(keyword_map: dict, plog: TruthSocialPipelineLogger = None) -> list:
    """
    Best-effort feedparser implementation against trumpstruth.org's RSS
    archive of @realDonaldTrump. If your validated RSS parsing logic
    differs (different URL/entry shape), replace the body of this
    function -- classify_topics/score_post/write_topic_outputs downstream
    stay the same either way.

    Uses the same make_post_record() schema as the live leg (§1.4) --
    fields the RSS leg can't populate (author_id, text_html, media,
    per-post engagement) are explicit None/[]/{0} instead of being
    omitted, so a downstream consumer doing post["engagement"]["replies"]
    can't KeyError on an RSS-sourced record.
    """
    import feedparser

    logger.info(f"[rss] fetching {TRUMPS_TRUTH_RSS_URL}")
    audit("rss_fetch_start", url=TRUMPS_TRUTH_RSS_URL)

    try:
        feed = feedparser.parse(TRUMPS_TRUTH_RSS_URL)
    except Exception as e:
        logger.exception("rss fetch failed")
        audit("rss_error", error=str(e), error_type=type(e).__name__)
        return []

    posts = []
    for entry in feed.entries:
        text_plain = strip_html(entry.get("summary", entry.get("title", "")))
        topic_hits = classify_topics(text_plain, keyword_map)
        if not topic_hits:
            topic_hits = [("uncategorized", [])]

        for topic, matched_variants in topic_hits:
            posts.append(make_post_record(
                post_id=entry.get("id", entry.get("link")),
                author_handle="realDonaldTrump",
                author_display_name="Donald J. Trump",
                created_at=entry.get("published"),
                text_plain=text_plain,
                url=entry.get("link"),
                topic=topic,
                matched_variant=matched_variants,
                topic_score=(
                    score_post(text_plain, matched_variants) if matched_variants else 0.5
                ),
                source="rss",
            ))

    logger.info(f"[rss] {len(posts)} entries processed")
    audit("rss_fetch_complete", entries=len(posts))

    # Incremental persistence for the RSS leg too: flush right after this
    # leg finishes rather than waiting for the whole hybrid run to end.
    if posts:
        counts = write_topic_outputs(posts, logger=logger)
        if plog:
            plog.increment_rows_collected(len(posts))
            plog.increment_rows_inserted(counts["inserted"])
            plog.increment_duplicates(counts["duplicates"] + counts["skipped_missing_id"])

    return posts


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------
def run_collection(mode: str = "hybrid", use_warp: bool = True) -> dict:
    run_start = datetime.now(timezone.utc)
    audit("run_start", mode=mode, use_warp=use_warp)

    # Structured DB run-tracking (truth_social_pipeline_runs), mirroring
    # RedditPipelineLogger's start/finish lifecycle. A DB write failure here
    # is swallowed by the logger itself (_safe_db_operation) and never
    # blocks the actual scrape -- see utils/TruthSocialPipelineLogger.py.
    plog = TruthSocialPipelineLogger(pipeline_name="truth_social", item_type="POST")
    plog.start()
    _central_handler = _attach_central_handler(plog)

    try:
        prune_old_files(DATA_DIR, "truth_social_*.json", keep=DATA_RETENTION_KEEP, logger=logger)
        prune_old_files(LOG_DIR, "run_summary_*.json", keep=DATA_RETENTION_KEEP, logger=logger)

        keyword_map = load_keyword_map()
        plog.set_items_loaded(len(keyword_map))

        all_results = []
        error_count = 0
        total_variants_attempted = 0
        live_aborted_early = False
        topics_completed = 0

        if mode in ("live", "hybrid"):
            live_keyword_map, topic_offset, total_topics = _select_live_topic_batch(keyword_map)
            logger.info(
                f"[live] Batch selected {len(live_keyword_map)}/{total_topics} topics "
                f"(offset={topic_offset}): {list(live_keyword_map.keys())}"
            )
            with warp_proxy_scope(enabled=use_warp):
                live_posts, live_errors, live_variants, live_aborted_early = collect_live(
                    live_keyword_map, plog=plog
                )
            _advance_topic_batch_cursor(topic_offset, len(live_keyword_map), total_topics)
            all_results.extend(live_posts)
            error_count += live_errors
            total_variants_attempted += live_variants
            if live_errors:
                plog.warning(
                    f"{live_errors}/{live_variants} live search variants failed "
                    f"this run (see logs/audit_trail.jsonl for per-variant detail)"
                )

        if mode in ("rss", "hybrid"):
            # deliberately OUTSIDE warp_proxy_scope -- direct connection
            all_results.extend(collect_rss(keyword_map, plog=plog))

        timestamp = run_start.strftime("%Y%m%d_%H%M%S")
        out_path = DATA_DIR / f"truth_social_{mode}_{timestamp}.json"
        atomic_write_json(out_path, all_results, indent=2, ensure_ascii=False)

        per_topic_counts = {}
        for p in all_results:
            per_topic_counts[p["topic"]] = per_topic_counts.get(p["topic"], 0) + 1
        plog.set_items_processed(len(per_topic_counts))

        # §4: output verification -- a run that comes back functionally empty
        # (every request blocked) used to still produce a "successful" run_end
        # event and summary file with nothing flagging it as a bad run.
        status = "ok"
        if live_aborted_early:
            status = "blocked"
        elif mode in ("live", "hybrid") and len(all_results) == 0:
            status = "empty"

        error_rate = (
            round(error_count / total_variants_attempted, 3) if total_variants_attempted else 0.0
        )

        run_summary = {
            "mode": mode,
            "status": status,
            "run_started": run_start.isoformat(),
            "run_finished": datetime.now(timezone.utc).isoformat(),
            "topics": sorted(per_topic_counts.keys()),
            "posts_total": len(all_results),
            "per_topic_counts": per_topic_counts,
            "live_leg_aborted_early": live_aborted_early,
            "error_count": error_count,
            "variants_attempted": total_variants_attempted,
            "error_rate": error_rate,
            "output_file": str(out_path),
        }

        # Push this run's posts straight into the DB -- no more separate
        # `python -m utils.truthsocial_db_insert` step. A DB failure here is
        # logged but never fails the run: the JSON output already succeeded
        # and stays the source of truth either way.
        try:
            db_counts = insert_all()
            run_summary["db_insert"] = db_counts
            logger.info(
                f"DB sync: {db_counts['inserted_or_updated']} upserted, "
                f"{db_counts['skipped_missing_id']} skipped (missing post_id)"
            )
        except Exception as db_exc:
            short_db = _short_err(db_exc)
            logger.error(f"DB sync failed (JSON output is still intact): {short_db}")
            run_summary["db_insert"] = {"error": short_db}

        if status != "ok":
            logger.warning(f"Run flagged as '{status}' -- see run_summary for details.")
            audit("run_flagged_low_yield", status=status, posts_total=len(all_results))

        summary_path = LOG_DIR / f"run_summary_{timestamp}.json"
        atomic_write_json(summary_path, run_summary, indent=2)

        audit("run_end", mode=mode, status=status, posts_total=len(all_results),
              output_file=str(out_path))
        logger.info(f"Run complete ({status}) -> {out_path}")
        logger.info(json.dumps(per_topic_counts, indent=2))

        # Map collector.py's own ok/blocked/empty status onto the
        # SUCCESS/PARTIAL_SUCCESS/FAILED vocabulary the pipeline_runs
        # dashboards already use for Reddit/YouTube/etc.
        if status == "ok":
            plog.finish_success(f"{len(all_results)} posts collected across {len(per_topic_counts)} topics.")
        elif status == "blocked":
            plog.finish_partial_success(
                "Live leg aborted early -- circuit breaker tripped "
                f"(likely Cloudflare block). {len(all_results)} posts collected before abort."
            )
        else:  # "empty"
            plog.finish_partial_success("Run completed but returned zero posts.")

        return run_summary

    except Exception as e:
        short_e = _short_err(e)
        friendly = plog.exception(e)
        audit("run_failed", mode=mode, error=short_e, error_type=type(e).__name__)
        plog.finish_failed(friendly)
        raise

    finally:
        _detach_central_handler(_central_handler)


if __name__ == "__main__":
    configure_logging()
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["live", "rss", "hybrid"], default="hybrid")
    parser.add_argument("--no-warp", action="store_true",
                         help="Skip the WARP proxy entirely for the live leg (direct connection).")
    args = parser.parse_args()
    summary = run_collection(args.mode, use_warp=not args.no_warp)
    print(json.dumps(summary, indent=2))
