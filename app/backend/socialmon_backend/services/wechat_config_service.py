"""WeChat keyword configuration service backed by public.monitor_targets."""

from socialmon_backend.services.monitor_targets_service import (
    item_add,
    item_delete,
    item_list,
    item_toggle,
    item_update,
)

PLATFORM = "wechat"
TYPE = "keyword"


def load_keywords():
    """Return all WeChat keywords, enabled and disabled, as {id, keyword, enabled}."""
    return item_list(PLATFORM, TYPE, field="keyword")


def enabled_keywords() -> set[str]:
    return {
        item["keyword"]
        for item in load_keywords()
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
