import json
import logging
import os
from pathlib import Path

from socialmon_backend.services.baidu_video_config_service import (
    load_keywords,
    add_keyword,
    update_keyword,
    delete_keyword,
    toggle_keyword,
)
from socialmon_backend.services.target_stats_service import attach_stats, key_keyword

logger = logging.getLogger(__name__)

JSON_FILES = (
    ("keywords_en.json", "en"),
    ("keywords_zh.json", "zh"),
)

# Keys that just wrap a list of keywords (not a category name).
WRAPPER_KEYS = {"keywords", "items", "data", "terms", "list"}
TEXT_KEYS = ("keyword", "value", "term", "word", "name", "text")
GROUP_KEYS = ("group", "category", "group_name")


# ============================================================
# Locate + read the JSON files
# ============================================================

def _find_json_dir() -> Path | None:
    """Find the folder holding keywords_en.json / keywords_zh.json."""
    env_dir = os.getenv("BAIDU_VIDEO_KEYWORDS_DIR")
    if env_dir and Path(env_dir).is_dir():
        return Path(env_dir)

    here = Path(__file__).resolve()

    for parent in here.parents:
        social_media = parent / "social_media"
        if not social_media.is_dir():
            continue

        for name, _lang in JSON_FILES:
            for match in social_media.rglob(name):
                return match.parent

    return None


def _extract(data, group: str) -> list[tuple[str, str]]:
    """Pull (keyword, group) pairs out of any common JSON layout."""
    found: list[tuple[str, str]] = []

    if isinstance(data, str):
        text = data.strip()
        if text:
            found.append((text, group))

    elif isinstance(data, list):
        for item in data:
            found.extend(_extract(item, group))

    elif isinstance(data, dict):
        text_key = next((k for k in TEXT_KEYS if k in data), None)

        if text_key and isinstance(data[text_key], str):
            item_group = next(
                (str(data[k]) for k in GROUP_KEYS if data.get(k)),
                group,
            )
            text = data[text_key].strip()
            if text:
                found.append((text, item_group))
        else:
            for key, value in data.items():
                sub_group = group if key.lower() in WRAPPER_KEYS else str(key)
                found.extend(_extract(value, sub_group))

    return found


def _load_json_keywords() -> list[dict]:
    """Merge keywords_en.json + keywords_zh.json, de-duplicated."""
    folder = _find_json_dir()
    if not folder:
        logger.warning("Baidu Video keyword JSON folder not found.")
        return []

    merged: list[dict] = []
    seen: set[str] = set()

    for filename, lang in JSON_FILES:
        path = folder / filename
        if not path.is_file():
            continue

        try:
            with open(path, "r", encoding="utf-8-sig") as f:
                data = json.load(f)
        except (OSError, ValueError) as exc:
            logger.warning("Could not read %s: %s", path, exc)
            continue

        for keyword, group in _extract(data, lang):
            key = keyword.lower()
            if key in seen:
                continue
            seen.add(key)
            merged.append({"keyword": keyword, "group": group})

    return merged


# ============================================================
# Seed DB once if empty
# ============================================================

def _seed_if_empty() -> None:
    try:
        if load_keywords():
            return
    except Exception as exc:
        logger.warning("Could not load keywords: %s", exc)
        return

    for item in _load_json_keywords():
        try:
            add_keyword(item["keyword"], item["group"])
        except Exception as exc:
            logger.warning(
                "Could not seed keyword %r: %s", item["keyword"], exc
            )


# ============================================================
# Public API used by the router
# ============================================================

def get_keywords():
    # Collection stats per keyword (total posts, latest post, last run).
    return attach_stats(_get_keywords(), "baidu_video_keyword", key_keyword())


def _get_keywords():
    _seed_if_empty()

    try:
        stored = load_keywords()
    except Exception as exc:
        logger.warning("Could not load keywords: %s", exc)
        stored = []

    if stored:
        # Expose "group" to the UI; stored as "category".
        return [
            {
                "id": k["id"],
                "keyword": k["keyword"],
                "group": k.get("category", "general"),
                "enabled": k.get("enabled", True),
            }
            for k in sorted(stored, key=lambda k: k["keyword"].lower())
        ]

    # Fallback (read-only): show the JSON keywords even if the DB write failed.
    return [
        {
            "id": index + 1,
            "keyword": item["keyword"],
            "group": item["group"],
            "enabled": True,
        }
        for index, item in enumerate(
            sorted(_load_json_keywords(), key=lambda k: k["keyword"].lower())
        )
    ]


def create_keyword(keyword: str, group: str = "general"):
    return add_keyword(keyword, group)


def edit_keyword(keyword_id: int, keyword: str, group: str | None = None):
    return update_keyword(keyword_id, keyword, group)


def remove_keyword(keyword_id: int):
    return delete_keyword(keyword_id)


def enable_disable_keyword(keyword_id: int):
    return toggle_keyword(keyword_id)