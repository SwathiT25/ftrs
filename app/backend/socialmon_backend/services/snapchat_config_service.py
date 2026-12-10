"""Snapchat keywords backed by public.monitor_targets (platform='snapchat', target_type='keyword')."""

from socialmon_backend.services.monitor_targets_service import (
    item_add,
    item_delete,
    item_list,
    item_toggle,
    item_update,
)

PLATFORM = "snapchat"
TARGET_TYPE = "keyword"


def load_keywords():
    return {
        "keywords": item_list(
            PLATFORM, TARGET_TYPE, field="keyword", sort_alpha=True
        )
    }


def save_keywords(_data):
    return None


def add_keyword(keyword: str):
    return item_add(PLATFORM, TARGET_TYPE, keyword)


def update_keyword(keyword_id: int, new_keyword: str):
    return item_update(PLATFORM, TARGET_TYPE, keyword_id, new_keyword)


def delete_keyword(keyword_id: int):
    return item_delete(PLATFORM, TARGET_TYPE, keyword_id)


def toggle_keyword(keyword_id: int):
    return item_toggle(PLATFORM, TARGET_TYPE, keyword_id)
