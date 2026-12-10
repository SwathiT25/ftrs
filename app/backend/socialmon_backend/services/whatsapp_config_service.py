"""WhatsApp channels backed by public.monitor_targets (platform='whatsapp', target_type='channel')."""

from socialmon_backend.services.monitor_targets_service import (
    entity_add,
    entity_list,
    entity_update,
    item_delete,
    item_toggle,
)

PLATFORM = "whatsapp"
TARGET_TYPE = "channel"


def load_channels():
    return {
        "channels": [
            {
                "id": row["id"],
                "name": row["value"],
                "enabled": row["enabled"],
            }
            for row in entity_list(PLATFORM, TARGET_TYPE)
        ]
    }


def save_channels(_data):
    return None


def add_channel(name: str):
    return entity_add(PLATFORM, TARGET_TYPE, name, dedupe_on="value")


def update_channel(channel_id: int, name: str):
    return entity_update(PLATFORM, TARGET_TYPE, channel_id, name, dedupe_on="value")


def delete_channel(channel_id: int):
    return item_delete(PLATFORM, TARGET_TYPE, channel_id)


def toggle_channel(channel_id: int):
    return item_toggle(PLATFORM, TARGET_TYPE, channel_id)
