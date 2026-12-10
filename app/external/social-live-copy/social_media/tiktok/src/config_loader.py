"""Loads the TikTok keywords from public.monitor_targets (formerly config/keywords.json)."""

import logging
import sys
from pathlib import Path
from typing import Dict, List, Tuple

logger = logging.getLogger("tiktok_scraper.config_loader")


class ConfigError(Exception):
    """Raised when the keywords config file is missing or malformed."""


# Offset used only when a monitor_targets.id would collide with an imported src_id, so the
# ascending-id batch rotation (src/progress.py) always sees unique, stable ids.
NEW_ID_OFFSET = 1_000_000


def _social_media_root_on_path() -> None:
    root = str(Path(__file__).resolve().parents[2])   # social_media/ (target_store.py)
    if root not in sys.path:
        sys.path.append(root)


def load_keywords(config_path: str) -> List[Tuple[int, str]]:
    """Return the enabled keywords as a list of (id, keyword) tuples, in the same
    shape the JSON loader produced. They are read from public.monitor_targets
    (platform=tiktok, target_type=keyword, enabled rows, ordered by sort_order,id).
    The id is the original keyword id kept in extra.src_id, else monitor_targets.id (the
    rotation cursor in logs/progress.json is keyed on it). config_path is only used for log messages and
    for the progress-file key; no file is read. Raises ConfigError (fail closed, no
    file fallback) if the database cannot be read or an id is duplicated.
    """
    try:
        _social_media_root_on_path()
        from target_store import load_target_rows
        rows = load_target_rows("tiktok", "keyword")
    except Exception as exc:
        raise ConfigError(f"Could not load TikTok keywords from public.monitor_targets: {exc}") from exc

    def _is_int(v) -> bool:
        return isinstance(v, int) and not isinstance(v, bool)

    # ids imported from the old file (extra.src_id) win; rows without one (added later through
    # the UI/DB) use their monitor_targets.id, or NEW_ID_OFFSET + id if that would collide.
    used = {(r.get("extra") or {}).get("src_id") for r in rows if _is_int((r.get("extra") or {}).get("src_id"))}
    enabled_keywords: List[Tuple[int, str]] = []
    seen_ids: Dict[int, str] = {}
    for row in rows:
        keyword = str(row["value"] or "").strip()
        if not keyword:
            continue
        src_id = (row.get("extra") or {}).get("src_id")
        if _is_int(src_id):
            entry_id = src_id
        else:
            entry_id = int(row["id"])
            if entry_id in used:
                entry_id += NEW_ID_OFFSET
        if entry_id in seen_ids:
            raise ConfigError(
                f"Duplicate id {entry_id} (keyword={keyword!r}) - already used by {seen_ids[entry_id]!r}"
            )
        seen_ids[entry_id] = keyword
        enabled_keywords.append((entry_id, keyword))

    logger.info(
        "Keywords loaded from public.monitor_targets (tiktok/keyword): %d enabled", len(enabled_keywords),
    )
    return enabled_keywords
