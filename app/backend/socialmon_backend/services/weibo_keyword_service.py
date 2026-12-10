"""Weibo keywords live in public.monitor_targets (platform='weibo',
target_type='keyword'); the scraper (Weibo/src/db_loader.py) reads the same
rows. Row ids are monitor_targets.id. extra (startDate/endDate) is never
touched by the UI."""
from socialmon_backend.services.monitor_targets_service import (
    item_add,
    item_delete,
    item_list,
    item_toggle,
    item_update,
)
from socialmon_backend.services.target_stats_service import attach_stats, key_keyword

PLATFORM = "weibo"
TYPE = "keyword"


def list_keywords():
    """Plain keyword list (no collection stats) for internal callers."""
    return item_list(PLATFORM, TYPE, field="keyword")


def get_keywords():
    """Keyword list for the Keywords page, with the per-keyword collection
    stats (total posts, latest post, last scraped at, posts last run)."""
    return attach_stats(list_keywords(), "weibo_keyword", key_keyword())


def create_keyword(keyword: str):
    return item_add(PLATFORM, TYPE, keyword)


def edit_keyword(keyword_id: int, keyword: str):
    return item_update(PLATFORM, TYPE, keyword_id, keyword)


def remove_keyword(keyword_id: int):
    # False when the id does not exist (as before).
    return item_delete(PLATFORM, TYPE, keyword_id, strict=True)


def enable_disable_keyword(keyword_id: int):
    return item_toggle(PLATFORM, TYPE, keyword_id)
