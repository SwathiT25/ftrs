"""Baidu Image keywords now live in public.monitor_targets
(platform='baidu_image', target_type='keyword'); group_name is the category.

Same function names and return shapes as the old keywords.json version: items
are {id, keyword, category, enabled}, "category" being the row's group_name
("general" when NULL). The scraper (BaiduImage/run.py) reads the same rows.
"""
from socialmon_backend.services.monitor_targets_service import (
    item_add,
    item_delete,
    item_list,
    item_toggle,
    item_update,
)

PLATFORM = "baidu_image"
TYPE = "keyword"


def _norm_group(group: str | None) -> str | None:
    g = (group or "").strip().lower()
    return g or None


def load_keywords():
    return item_list(PLATFORM, TYPE, field="keyword", group_field="category")


def add_keyword(keyword: str, group: str = "general"):
    return item_add(PLATFORM, TYPE, keyword, _norm_group(group) or "general")


def update_keyword(keyword_id: int, new_keyword: str, group: str | None = None):
    # group None / "" leaves the existing category untouched (as before).
    return item_update(PLATFORM, TYPE, keyword_id, new_keyword, _norm_group(group))


def delete_keyword(keyword_id: int):
    return item_delete(PLATFORM, TYPE, keyword_id)


def toggle_keyword(keyword_id: int):
    return item_toggle(PLATFORM, TYPE, keyword_id)
