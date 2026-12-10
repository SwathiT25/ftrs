"""Tracks a rotating cursor (the last processed keyword id) so repeated
--batch-size runs continuously advance through config/keywords.json in
ascending id order, wrapping back to the lowest id once the highest is
passed, instead of losing their place between runs.
"""

import json
import logging
from pathlib import Path
from typing import Optional

logger = logging.getLogger("tiktok_scraper.progress")


def _read(progress_path: Path) -> dict:
    if not progress_path.is_file():
        return {}
    try:
        return json.loads(progress_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning(
            "Could not read progress file %s (%s); starting from the beginning",
            progress_path, exc,
        )
        return {}


def load_progress(progress_path: str, config_path: str) -> Optional[int]:
    """Return the last processed keyword id for this config file, or
    None if there is no saved progress, the file is unreadable/malformed,
    belongs to a different config file, or was saved in an older format
    (e.g. before this rotating-cursor design) - in all those cases the
    next batch starts from the lowest id.
    """
    path = Path(progress_path)
    data = _read(path)

    if not isinstance(data, dict) or data.get("config_path") != config_path:
        if data:
            logger.info(
                "Progress file %s does not match current config %s; "
                "starting from the beginning",
                path, config_path,
            )
        return None

    last_processed_id = data.get("last_processed_id")
    if last_processed_id is not None and not isinstance(last_processed_id, int):
        logger.warning(
            "Progress file %s has an invalid 'last_processed_id' field; "
            "starting from the beginning",
            path,
        )
        return None

    return last_processed_id


def save_progress(progress_path: str, config_path: str, last_processed_id: int) -> None:
    """Persist the last processed keyword id, along with the config file
    it belongs to."""
    path = Path(progress_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {"config_path": config_path, "last_processed_id": last_processed_id},
            indent=2,
        ),
        encoding="utf-8",
    )
    logger.debug("Progress saved to %s: last_processed_id=%s", path, last_processed_id)


def reset_progress(progress_path: str) -> None:
    """Delete any saved progress, so the next batch starts from the
    lowest keyword id again."""
    path = Path(progress_path)
    if path.is_file():
        path.unlink()
        logger.info("Progress file %s removed; next batch starts from the beginning", path)
    else:
        logger.debug("Progress file %s did not exist; nothing to reset", path)
