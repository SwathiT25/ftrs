"""
common.py
---------
Shared logic used by the collector:
  - collector.py   (truthbrush live leg via WARP, and the trumpstruth.org RSS leg)

(Note: this module's docstring previously also referenced
`truth_social_botasaurus.py` and `rss_collector.py` -- those scripts no longer
exist in this repo; RSS collection was folded into collector.py's
`--mode rss`, and no botasaurus fallback script currently ships here. See
CLOUDFLARE_BYPASS.md for the current state of the Cloudflare-bypass options.)

Keeping scoring/output/audit in one place means a post from any collection
leg lands in the same output/<topic>/posts.json structure with a directly
comparable topic_score, and every leg writes to the same audit trail.
"""

import atexit
import json
import logging
import os
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"
LOG_DIR = BASE_DIR / "logs"
OUTPUT_DIR.mkdir(exist_ok=True)
LOG_DIR.mkdir(exist_ok=True)

AUDIT_PATH = LOG_DIR / "audit_trail.jsonl"
AUDIT_ROTATE_BYTES = int(os.getenv("AUDIT_ROTATE_BYTES", 10_000_000))  # 10 MB
RUN_ID = uuid.uuid4().hex[:12]  # shared per-process; each script run gets its own

_audit_logger = logging.getLogger("audit")

# --------------------------------------------------------------------------
# Atomic file writes -- write to a temp file in the same directory, then
# os.replace() into place. Atomic on both POSIX and Windows, so a process
# killed mid-write leaves the *old* file intact instead of a truncated/
# corrupt one.
# --------------------------------------------------------------------------
def atomic_write_json(path, data, **json_kwargs):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, **json_kwargs)
        os.replace(tmp_name, path)
    except Exception:
        # Clean up the temp file if anything went wrong before the replace.
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


# --------------------------------------------------------------------------
# Audit trail -- a single file handle is opened lazily and held open for the
# life of the process (flushed after every write), instead of open+close on
# every single call. Rotates to audit_trail.jsonl.1 once it crosses
# AUDIT_ROTATE_BYTES so the file doesn't grow forever.
# --------------------------------------------------------------------------
_audit_fh = None


def _get_audit_fh():
    global _audit_fh
    if _audit_fh is None or _audit_fh.closed:
        _maybe_rotate_audit_log()
        _audit_fh = open(AUDIT_PATH, "a", encoding="utf-8")
        atexit.register(_close_audit_fh)
    return _audit_fh


def _maybe_rotate_audit_log():
    try:
        if AUDIT_PATH.exists() and AUDIT_PATH.stat().st_size >= AUDIT_ROTATE_BYTES:
            rotated = AUDIT_PATH.with_suffix(AUDIT_PATH.suffix + ".1")
            os.replace(AUDIT_PATH, rotated)
    except Exception as e:
        _audit_logger.error(f"audit rotation failed: {e}")


def _close_audit_fh():
    global _audit_fh
    if _audit_fh is not None and not _audit_fh.closed:
        try:
            _audit_fh.close()
        except Exception:
            pass


def audit(event: str, **fields):
    """Append one structured audit record (append-only JSONL).
    Never raises -- an audit-write failure should never take down a run."""
    record = {
        "event": event,
        "ts": datetime.now(timezone.utc).isoformat(),
        "run_id": RUN_ID,
        **fields,
    }
    try:
        fh = _get_audit_fh()
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        fh.flush()
    except Exception as e:
        _audit_logger.error(f"audit write failed: {e}")


# --------------------------------------------------------------------------
# Relevance scoring -- explainable, not ML, so it can be justified in an
# audit review (why did this post get topic X with score Y).
# --------------------------------------------------------------------------
NOISE_TERMS = [
    "buy now", "shop", "discount", "sale price", "free shipping",
    "add to cart", "dress", "gown", "wallpaper", "nail polish",
    "makeup", "lipstick", "curtains", "sofa",
]

CONTEXT_BOOST_TERMS = [
    "military", "army", "navy", "air force", "defence", "defense",
    "ministry", "border", "attack", "strike", "operation", "forces",
    "conflict", "security", "insurgent", "militant", "terrorist",
    "embassy", "diplomat", "government", "president", "prime minister",
    "election", "treaty", "launch", "missile", "satellite", "flood",
    "disaster", "relief", "rescue",
]


def score_post(text: str, matched_variants: list) -> float:
    """Weighted-signal relevance score in [0, 1]."""
    text_l = (text or "").lower()
    score = 0.0

    for v in matched_variants:
        words = v.split()
        score += 0.25 if len(words) >= 2 else 0.12  # multi-word phrase > single word

    boost_hits = sum(1 for term in CONTEXT_BOOST_TERMS if term in text_l)
    score += min(boost_hits * 0.08, 0.3)

    noise_hits = sum(1 for term in NOISE_TERMS if term in text_l)
    score -= min(noise_hits * 0.25, 0.6)

    return round(max(0.0, min(1.0, score)), 3)


def classify_topics(text: str, keyword_map: dict) -> list:
    """For sources not already topic-tagged (e.g. RSS entries), find every
    topic whose variant list matches this text. Returns [(topic, [variants]), ...]."""
    text_l = (text or "").lower()
    hits = []
    for topic, variants in keyword_map.items():
        matched = [v for v in variants if v.lower() in text_l]
        if matched:
            hits.append((topic, matched))
    return hits


# --------------------------------------------------------------------------
# Shared post-record schema -- BOTH collection legs (live/truthbrush and
# rss) build their post dicts through this function, so every record has
# the same set of keys regardless of source. Fields a given leg can't
# populate get an explicit None/0/[] rather than being omitted, so
# downstream code can safely do post["engagement"]["replies"] on any record.
# --------------------------------------------------------------------------
def make_post_record(
    *,
    post_id,
    author_handle=None,
    author_display_name=None,
    author_id=None,
    created_at=None,
    text_html=None,
    text_plain="",
    url=None,
    topic,
    matched_variant=None,
    topic_score=0.0,
    media=None,
    engagement=None,
    source,
    collected_at=None,
) -> dict:
    return {
        "post_id": post_id,
        "author_handle": author_handle,
        "author_display_name": author_display_name,
        "author_id": author_id,
        "created_at": created_at,
        "text_html": text_html,
        "text_plain": text_plain,
        "url": url,
        "topic": topic,
        "matched_variant": matched_variant,
        "topic_score": topic_score,
        "media": media if media is not None else [],
        "engagement": engagement if engagement is not None else {
            "replies": 0, "reblogs": 0, "favourites": 0,
        },
        "source": source,
        "collected_at": collected_at or datetime.now(timezone.utc).isoformat(),
    }


# --------------------------------------------------------------------------
# Topic-folder output: output/<topic>/posts.json, deduped + score-sorted.
# Called incrementally (per topic, or per leg) by collector.py rather than
# once at the very end of a run -- see collector.py's run_collection().
# --------------------------------------------------------------------------
def write_topic_outputs(posts: list, logger=None):
    """Returns a counts dict: {"inserted": N, "duplicates": N, "skipped_missing_id": N}
    -- new-vs-existing-history counts across all topics touched in this call,
    so callers (e.g. TruthSocialPipelineLogger via collector.py) can report
    accurate rows_inserted/duplicates_skipped without re-deriving them."""
    log = logger or logging.getLogger("common")
    by_topic = {}
    for p in posts:
        by_topic.setdefault(p["topic"], []).append(p)

    totals = {"inserted": 0, "duplicates": 0, "skipped_missing_id": 0}

    for topic, topic_posts in by_topic.items():
        topic_dir = OUTPUT_DIR / topic
        topic_dir.mkdir(parents=True, exist_ok=True)
        out_path = topic_dir / "posts.json"

        existing = []
        if out_path.exists():
            try:
                with open(out_path, "r", encoding="utf-8") as f:
                    existing = json.load(f)
            except (json.JSONDecodeError, OSError) as e:
                # A truncated/corrupt file from a killed prior run used to
                # crash every future run for this topic with no recovery
                # path. Now: log loudly, quarantine the bad file, and start
                # this topic's history fresh instead of losing the whole run.
                quarantine_path = out_path.with_suffix(".json.corrupt")
                log.error(
                    f"[{topic}] existing posts.json is corrupt/unreadable "
                    f"({e}); quarantining to {quarantine_path.name} and "
                    f"starting this topic's history fresh."
                )
                audit("corrupt_output_quarantined", topic=topic,
                      path=str(out_path), error=str(e))
                try:
                    os.replace(out_path, quarantine_path)
                except OSError:
                    pass
                existing = []

        # Guard against None/missing post_id: a malformed API response
        # could otherwise collapse every ID-less post into one dedup
        # bucket and silently drop all but one.
        skipped = 0
        valid_new = []
        for p in topic_posts:
            pid = p.get("post_id")
            if not pid:
                skipped += 1
                continue
            valid_new.append(p)
        if skipped:
            log.warning(f"[{topic}] skipped {skipped} post(s) with missing/None post_id")
            audit("posts_skipped_missing_id", topic=topic, count=skipped)

        seen_ids = {p.get("post_id") for p in existing}
        new_this_topic = [p for p in valid_new if p.get("post_id") not in seen_ids]
        merged = existing + new_this_topic
        merged.sort(key=lambda p: p.get("topic_score", 0), reverse=True)

        atomic_write_json(out_path, merged, indent=2, ensure_ascii=False)

        log.info(
            f"[{topic}] {len(new_this_topic)} new -> {len(merged)} total in {out_path}"
        )

        totals["inserted"] += len(new_this_topic)
        totals["duplicates"] += len(valid_new) - len(new_this_topic)
        totals["skipped_missing_id"] += skipped

    audit("topic_outputs_written", topics=sorted(by_topic.keys()),
          posts_total=len(posts))
    return totals


# --------------------------------------------------------------------------
# Retention -- keep the last N timestamped dump files in a directory
# (data/truth_social_*.json, logs/run_summary_*.json) instead of growing
# forever. Called from collector.py at the start of a run.
# --------------------------------------------------------------------------
def prune_old_files(directory: Path, pattern: str, keep: int = 20, logger=None):
    log = logger or logging.getLogger("common")
    directory = Path(directory)
    if not directory.exists():
        return
    files = sorted(directory.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in files[keep:]:
        try:
            old.unlink()
        except OSError as e:
            log.warning(f"could not prune {old}: {e}")
    if len(files) > keep:
        log.info(f"pruned {len(files) - keep} old file(s) matching {pattern!r} in {directory}")
