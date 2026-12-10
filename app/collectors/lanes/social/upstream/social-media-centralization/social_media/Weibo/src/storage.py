"""Append-only JSONL output with dedup keyed on the post's weiboId (falls
back to id if weiboId is ever missing). Incoming rows are validated before
being written — a malformed or incomplete row is rejected (logged and
counted), rather than crashing or being silently persisted as-is. A write
failure (e.g. disk full, permissions) is tracked as its own distinct
outcome, never confused with a rejected row — one is a data problem, the
other is an infrastructure problem, and conflating them misleads anyone
debugging an incident from the logs afterward."""

import json
import logging
from pathlib import Path

from .run_log import fmt

logger = logging.getLogger(__name__)


class OutputStore:
    def __init__(self, output_path, run_logger=None):
        self.path = Path(output_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.run_logger = run_logger
        self.seen_ids = set()
        self._load_existing_ids()

    def _load_existing_ids(self):
        if not self.path.exists():
            return
        with self.path.open("r", encoding="utf-8") as f:
            for line_num, line in enumerate(f, start=1):
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    logger.warning(
                        "Skipping malformed JSON on line %d of %s", line_num, self.path
                    )
                    continue
                post_id = _get_post_id(row)
                if post_id is not None:
                    self.seen_ids.add(post_id)
        logger.info("Loaded %d existing post IDs from %s", len(self.seen_ids), self.path)

    def record(self, row):
        """Validates, deduplicates, and appends one row to output.jsonl.

        Returns "appended", "duplicate", "rejected", or "write_failed".
        Never raises and never stops the rest of a keyword's results from
        being processed — one bad row, or one failed write, must not cost
        the rest of that keyword's data for this run.
        """
        reason = _validate_row(row)
        if reason is not None:
            description = _describe_row(row)
            logger.warning("Rejected row (%s): %s", reason, description)
            if self.run_logger is not None:
                self.run_logger.warning(f"[REJECTED] {fmt(Reason=reason, Row=description)}")
            return "rejected"

        post_id = _get_post_id(row)  # guaranteed non-None once validation passes
        if post_id in self.seen_ids:
            return "duplicate"

        try:
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False))
                f.write("\n")
        except OSError as e:
            logger.error("Failed to write row (weiboId=%s) to %s: %s", post_id, self.path, e)
            if self.run_logger is not None:
                self.run_logger.error(f"[WRITE_FAILURE] {fmt(WeiboId=post_id, Path=str(self.path), Error=str(e))}")
            return "write_failed"

        self.seen_ids.add(post_id)
        return "appended"


def _validate_row(row):
    """Returns None if row is acceptable to store, else a short reason why not."""
    if not isinstance(row, dict):
        return f"not a JSON object (got {type(row).__name__})"
    if not row.get("weiboId") and not row.get("id"):
        return "missing both weiboId and id"
    if not row.get("postedAt"):
        return "missing postedAt"
    if not row.get("text"):
        return "missing or empty text"
    return None


def _describe_row(row):
    """Short, safe-to-log summary of a row that failed validation."""
    if isinstance(row, dict):
        return f"dict with keys={sorted(row.keys())}"
    text = repr(row)
    if len(text) > 200:
        text = text[:200] + "...(truncated)"
    return f"{type(row).__name__}: {text}"


def _get_post_id(row):
    if not isinstance(row, dict):
        return None
    post_id = row.get("weiboId")
    if post_id:
        return post_id
    post_id = row.get("id")
    if post_id:
        return post_id
    return None
