"""Instagram hashtags & profiles backed by public.monitor_targets."""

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

PLATFORM = "instagram"


def load_hashtags():
    return {
        "hashtags": item_list(
            PLATFORM, "hashtag", field="keyword", sort_alpha=True
        )
    }


def save_hashtags(_data):
    return None


def add_hashtag(keyword: str):
    return item_add(PLATFORM, "hashtag", keyword)


def update_hashtag(hashtag_id: int, new_keyword: str):
    return item_update(PLATFORM, "hashtag", hashtag_id, new_keyword)


def delete_hashtag(hashtag_id: int):
    return item_delete(PLATFORM, "hashtag", hashtag_id)


def toggle_hashtag(hashtag_id: int):
    return item_toggle(PLATFORM, "hashtag", hashtag_id)


def load_profiles():
    return {
        "profiles": [
            {
                "id": row["id"],
                "profile": row["value"],
                "enabled": row["enabled"],
            }
            for row in entity_list(PLATFORM, "profile")
        ]
    }


def save_profiles(_data):
    return None


def add_profile(profile: str):
    return entity_add(PLATFORM, "profile", profile, dedupe_on="value")


def update_profile(profile_id: int, new_profile: str):
    return entity_update(
        PLATFORM, "profile", profile_id, new_profile, dedupe_on="value"
    )


def delete_profile(profile_id: int):
    return item_delete(PLATFORM, "profile", profile_id)


def toggle_profile(profile_id: int):
    return item_toggle(PLATFORM, "profile", profile_id)
