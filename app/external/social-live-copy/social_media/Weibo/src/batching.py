"""Batch-wise keyword rotation.

BATCH_SIZE=0 means "run all enabled keywords in one go" (handled directly in
main.py, no state involved). BATCH_SIZE>0 means "run a rotating slice of
BATCH_SIZE keywords each invocation," resuming from where the previous
invocation left off via a small persisted cursor keyed on keyword id (not
list position, so the rotation stays correct even if keywords.json is
hand-edited — entries added, removed, reordered, or toggled — between runs).
"""

import json
import logging
from pathlib import Path

logger = logging.getLogger(__name__)


def load_last_processed_id(state_path):
    path = Path(state_path)
    if not path.exists():
        return None
    try:
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        logger.warning(
            "Could not read batch state file %s (%s); restarting the batch cycle from the beginning.",
            path, e,
        )
        return None
    return data.get("last_processed_id")


def save_last_processed_id(state_path, last_processed_id):
    path = Path(state_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump({"last_processed_id": last_processed_id}, f)


def select_batch(enabled_entries, batch_size, last_processed_id):
    """Returns the slice of enabled_entries to run this invocation.

    Resumes right after the entry whose id matches last_processed_id. If
    last_processed_id is None, or no longer matches any currently-enabled
    entry (removed/disabled since), restarts the cycle from the beginning.
    Wraps back to the beginning once the previous run finished the last
    entry in the list.
    """
    if not enabled_entries:
        return []

    start = 0
    if last_processed_id is not None:
        for i, entry in enumerate(enabled_entries):
            if entry["id"] == last_processed_id:
                start = i + 1
                break
        else:
            logger.warning(
                "last_processed_id=%r no longer matches an enabled keyword; "
                "restarting the batch cycle from the beginning.",
                last_processed_id,
            )
            start = 0

    if start >= len(enabled_entries):
        start = 0

    return enabled_entries[start:start + batch_size]
