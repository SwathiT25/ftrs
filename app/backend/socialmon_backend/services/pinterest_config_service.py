"""
Pinterest keyword configuration service.

Keywords are stored in public.monitor_targets:
    platform = 'pinterest'
    target_type = 'keyword'
"""

from socialmon_backend.services.monitor_targets_service import (
    item_add,
    item_delete,
    item_list,
    item_toggle,
    item_update,
)

PLATFORM = "pinterest"
TYPE = "keyword"


def get_keywords():
    """Return all keywords, enabled and disabled, as {id, keyword, enabled}."""
    return item_list(PLATFORM, TYPE, field="keyword")


def enabled_keywords() -> set[str]:
    """Return enabled keywords for statistics."""
    return {
        item["keyword"]
        for item in get_keywords()
        if item.get("enabled") and item.get("keyword")
    }


def add_keyword(keyword: str):
    return item_add(PLATFORM, TYPE, keyword)


def update_keyword(keyword_id: int, new_keyword: str):
    return item_update(PLATFORM, TYPE, keyword_id, new_keyword)


def delete_keyword(keyword_id: int):
    return item_delete(PLATFORM, TYPE, keyword_id)


def toggle_keyword(keyword_id: int):
    return item_toggle(PLATFORM, TYPE, keyword_id)
