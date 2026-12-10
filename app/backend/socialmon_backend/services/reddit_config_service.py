"""Reddit keywords & hashtags backed by public.monitor_targets."""

from socialmon_backend.services.monitor_targets_service import (
    item_add,
    item_delete,
    item_list,
    item_toggle,
    item_update,
)

PLATFORM = "reddit"


def load_keywords():
    return {
        "keywords": item_list(
            PLATFORM,
            "keyword",
            field="keyword",
            group_field="group",
            sort_alpha=True,
        )
    }


def save_keywords(_data):
    return None


def add_keyword(keyword: str, group: str = "general"):
    return item_add(PLATFORM, "keyword", keyword, group=group)


def update_keyword(keyword_id: int, new_keyword: str):
    return item_update(PLATFORM, "keyword", keyword_id, new_keyword)


def delete_keyword(keyword_id: int):
    return item_delete(PLATFORM, "keyword", keyword_id)


def toggle_keyword(keyword_id: int):
    return item_toggle(PLATFORM, "keyword", keyword_id)


def load_hashtags():
    return {
        "hashtags": item_list(
            PLATFORM, "hashtag", field="hashtag", sort_alpha=True
        )
    }


def save_hashtags(_data):
    return None


def add_hashtag(hashtag: str):
    return item_add(PLATFORM, "hashtag", hashtag)


def update_hashtag(hashtag_id: int, new_hashtag: str):
    return item_update(PLATFORM, "hashtag", hashtag_id, new_hashtag)


def delete_hashtag(hashtag_id: int):
    return item_delete(PLATFORM, "hashtag", hashtag_id)


def toggle_hashtag(hashtag_id: int):
    return item_toggle(PLATFORM, "hashtag", hashtag_id)
