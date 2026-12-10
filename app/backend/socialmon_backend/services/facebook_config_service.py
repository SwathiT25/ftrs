"""Facebook keywords & profiles backed by public.monitor_targets."""

from socialmon_backend.services.monitor_targets_service import (
    entity_add,
    entity_list,
    entity_update,
    item_add,
    item_delete,
    item_list,
    item_toggle,
    item_update,
)

PLATFORM = "facebook"


def load_config():
    return {"TREND_KEYWORDS": load_keywords()}


def save_config(_data):
    return None


def load_keywords():
    return item_list(PLATFORM, "keyword", field="keyword", sort_alpha=True)


def add_keyword(keyword: str):
    return item_add(PLATFORM, "keyword", keyword)


def update_keyword(keyword_id: int, new_keyword: str):
    return item_update(PLATFORM, "keyword", keyword_id, new_keyword)


def delete_keyword(keyword_id: int):
    return item_delete(PLATFORM, "keyword", keyword_id)


def toggle_keyword(keyword_id: int):
    return item_toggle(PLATFORM, "keyword", keyword_id)


def load_profile_config():
    return {"PROFILES": load_profiles()}


def save_profile_config(_data):
    return None


def load_profiles():
    return [
        {
            "id": row["id"],
            "name": row["value"],
            "url": row["url"],
            "enabled": row["enabled"],
        }
        for row in entity_list(PLATFORM, "profile")
    ]


def add_profile(name: str, url: str):
    return entity_add(
        PLATFORM, "profile", name, url=url, dedupe_on="value"
    )


def update_profile(profile_id: int, name: str, url: str):
    return entity_update(
        PLATFORM, "profile", profile_id, name, url=url, dedupe_on="value"
    )


def delete_profile(profile_id: int):
    return item_delete(PLATFORM, "profile", profile_id)


def toggle_profile(profile_id: int):
    return item_toggle(PLATFORM, "profile", profile_id)
