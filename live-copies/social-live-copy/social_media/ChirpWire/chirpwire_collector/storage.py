from __future__ import annotations

import json
import logging
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from . import config
from .parser import ParsedPost

logger = logging.getLogger("chirpwire.storage")

OUTPUT_FILENAME = "output.jsonl"


def output_file() -> Path:
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    return config.OUTPUT_DIR / OUTPUT_FILENAME


def _iter_records(path: Path):
    if not path.exists():
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                logger.warning("Skipping unparseable line in %s", path)


def load_existing_keys() -> set[tuple[str, str]]:
    """(post_id, hashtag_queried) pairs already on file, across all hashtags
    and all prior runs.
    """
    return {
        (record["post_id"], record["hashtag_queried"])
        for record in _iter_records(output_file())
        if record.get("post_id") and record.get("hashtag_queried")
    }


def append_posts(
    tag: str, posts: list[ParsedPost], run_started_at: datetime, existing_keys: set[tuple[str, str]]
) -> tuple[int, int]:
    """Append not-yet-seen posts for this hashtag to the single shared
    output/output.jsonl file (every hashtag, every run, one file).

    Dedup key is (post_id, hashtag_queried): overlapping hourly runs for the
    same hashtag never duplicate a post, but a post matching two different
    tracked hashtags still gets one line per hashtag it matched.

    `existing_keys` is mutated in place as new posts are written, so a
    single set loaded once per run (via load_existing_keys()) and threaded
    through every hashtag's call stays correct without re-reading the file.

    Returns (written, duplicates_skipped).
    """
    path = output_file()
    written = 0
    duplicates = 0
    with open(path, "a", encoding="utf-8") as f:
        for post in posts:
            key = (post.post_id, tag)
            if key in existing_keys:
                duplicates += 1
                continue
            record = asdict(post)
            record["hashtag_queried"] = tag
            record["fetched_at"] = run_started_at.astimezone(timezone.utc).isoformat()
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
            existing_keys.add(key)
            written += 1
    return written, duplicates


def has_prior_data(tag: str, existing_keys: set[tuple[str, str]]) -> bool:
    return any(key[1] == tag for key in existing_keys)
