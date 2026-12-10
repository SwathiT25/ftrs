"""Twitter (X) tracked profiles backed by public.monitor_targets (platform='twitter', target_type='username')."""

from socialmon_backend.services.monitor_targets_service import (
    entity_add,
    entity_list,
    entity_update,
    item_delete,
    item_toggle,
)

PLATFORM = "twitter"
TARGET_TYPE = "username"


def load_usernames():
    return [
        {
            "id": row["id"],
            "username": row["value"],
            "enabled": row["enabled"],
        }
        for row in entity_list(PLATFORM, TARGET_TYPE)
    ]


def save_usernames(_data):
    # Kept as a no-op stub for backward compatibility; mutations go directly to DB.
    return None


def get_profiles():
    return load_usernames()


def create_profile(username: str):
    return entity_add(PLATFORM, TARGET_TYPE, username, dedupe_on="value")


def edit_profile(profile_id: int, username: str):
    return entity_update(PLATFORM, TARGET_TYPE, profile_id, username, dedupe_on="value")


def remove_profile(profile_id: int):
    return item_delete(PLATFORM, TARGET_TYPE, profile_id)


def enable_disable_profile(profile_id: int):
    return item_toggle(PLATFORM, TARGET_TYPE, profile_id)
