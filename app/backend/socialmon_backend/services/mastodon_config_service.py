"""Mastodon hashtags now live in public.monitor_targets (platform='mastodon', target_type='hashtag').

Same function names and return shapes as the old version: each item is
{id, keyword, enabled}. Only the hashtag list moved. The run settings that sat
beside it in config/hashtag.json (hashtags_per_run, limit_per_request,
max_pages_per_run, window_hours) are still read from that file by the scraper
and are not touched here.
"""
from socialmon_backend.services.monitor_targets_service import (
    item_add,
    item_delete,
    item_list,
    item_toggle,
    item_update,
)

PLATFORM = "mastodon"
TYPE = "hashtag"


def load_hashtags():
    return item_list(PLATFORM, TYPE, field="keyword")


def enabled_hashtags() -> set[str]:
    return {i["keyword"] for i in load_hashtags() if i["enabled"] and i["keyword"]}


def add_hashtag(keyword: str):
    return item_add(PLATFORM, TYPE, keyword)


def update_hashtag(hashtag_id: int, new_keyword: str):
    return item_update(PLATFORM, TYPE, hashtag_id, new_keyword)


def delete_hashtag(hashtag_id: int):
    return item_delete(PLATFORM, TYPE, hashtag_id)


def toggle_hashtag(hashtag_id: int):
    return item_toggle(PLATFORM, TYPE, hashtag_id)
