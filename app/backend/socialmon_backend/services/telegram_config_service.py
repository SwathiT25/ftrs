"""Telegram channels backed by public.monitor_targets (platform='telegram', target_type='channel')."""

from socialmon_backend.services.monitor_targets_service import (
    entity_add,
    entity_list,
    entity_update,
    item_delete,
    item_toggle,
)

PLATFORM = "telegram"
TARGET_TYPE = "channel"


def load_config():
    return load_channels()


def save_config(_data):
    return None


def _normalize_channels(data):
    if isinstance(data, dict):
        return data.get("channels", [])
    return list(data or [])


def load_channels():
    return {
        "channels": [
            {
                "id": row["id"],
                "name": row["value"],
                "url": row["url"],
                "channel_id": row["external_id"],
                "enabled": row["enabled"],
            }
            for row in entity_list(PLATFORM, TARGET_TYPE)
        ]
    }


def add_channel(name: str, url: str, channel_id: str):
    return entity_add(
        PLATFORM,
        TARGET_TYPE,
        name,
        url=url,
        external_id=channel_id,
        dedupe_on="value",
    )


def update_channel(
    channel_id: int,
    name: str,
    url: str,
    telegram_channel_id: str,
):
    return entity_update(
        PLATFORM,
        TARGET_TYPE,
        channel_id,
        name,
        url=url,
        external_id=telegram_channel_id,
        dedupe_on="value",
    )


def delete_channel(channel_id: int):
    return item_delete(PLATFORM, TARGET_TYPE, channel_id)


def toggle_channel(channel_id: int):
    return item_toggle(PLATFORM, TARGET_TYPE, channel_id)
