
"""
TikTok keyword configuration service.

Keywords are stored in public.monitor_targets:
    platform = 'tiktok'
    target_type = 'keyword'

Keeps the existing function names and return shapes so the router
and UI continue working unchanged.
"""

from socialmon_backend.services.monitor_targets_service import (
    item_add,
    item_delete,
    item_list,
    item_toggle,
    item_update,
)

PLATFORM = "tiktok"
TYPE = "keyword"


def load_keyword_entries():
    """Return all keywords, enabled and disabled, as {id, keyword, enabled}."""
    return item_list(PLATFORM, TYPE, field="keyword")


def enabled_keywords() -> set[str]:
    """Return enabled keywords for statistics."""
    return {
        item["keyword"]
        for item in load_keyword_entries()
        if item["enabled"] and item["keyword"]
    }


def add_keyword(keyword: str):
    """Insert a keyword into monitor_targets."""
    return item_add(PLATFORM, TYPE, keyword)


def update_keyword(keyword_id: int, new_keyword: str):
    """Update an existing keyword by its database ID."""
    return item_update(PLATFORM, TYPE, keyword_id, new_keyword)


def delete_keyword(keyword_id: int):
    """Delete a keyword by its database ID."""
    return item_delete(PLATFORM, TYPE, keyword_id)


def toggle_keyword(keyword_id: int):
    """Toggle the enabled status of a keyword."""
    return item_toggle(PLATFORM, TYPE, keyword_id)