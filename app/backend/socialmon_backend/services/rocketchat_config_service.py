"""Rocket.Chat channels live in public.monitor_targets
(platform='rocketchat', target_type='channel'); the scraper reads the same rows.

Row mapping: value = channel name, external_id = Rocket.Chat channel/room id,
group_name = workspace host, extra.workspace, url = join link. Rows with
target_type='username' (direct-message users) are not touched by this service.

Same function names and return shapes as the old config.json version: channels
are {id, name, channel_id, enabled}; "id" is monitor_targets.id.
"""
from socialmon_backend.services.monitor_targets_service import (
    entity_add,
    entity_list,
    entity_update,
    item_delete,
    item_toggle,
)

PLATFORM = "rocketchat"
TYPE = "channel"


def _clean(value) -> str:
    return str(value or "").strip()


def config_file():
    """Kept so rocketchat_debug_service keeps importing; there is no file any more."""
    return "monitor_targets (platform='rocketchat', target_type='channel')"


CONFIG_FILE = config_file()


def load_channels() -> list[dict]:
    return [
        {
            "id": r["id"],
            "name": r["value"],
            "channel_id": r["external_id"],
            "enabled": r["enabled"],
        }
        for r in entity_list(PLATFORM, TYPE)
    ]


def _dup(name: str, channel_id: str, ignore_id: int | None = None) -> bool:
    # Same rule as before: duplicate on channel id OR (case-insensitive) name,
    # across all workspaces.
    for r in entity_list(PLATFORM, TYPE):
        if r["id"] == ignore_id:
            continue
        if r["external_id"] == channel_id or r["value"].lower() == name.lower():
            return True
    return False


def add_channel(name: str, channel_id: str):
    name, channel_id = _clean(name), _clean(channel_id)
    if not name or not channel_id or _dup(name, channel_id):
        return False
    return entity_add(PLATFORM, TYPE, name, external_id=channel_id, dedupe_on="external_id")


def update_channel(channel_pk: int, name: str, channel_id: str):
    name, channel_id = _clean(name), _clean(channel_id)
    if not name or not channel_id or _dup(name, channel_id, ignore_id=channel_pk):
        return False
    return entity_update(
        PLATFORM, TYPE, channel_pk, name,
        external_id=channel_id, dedupe_on="external_id",
    )


def delete_channel(channel_pk: int):
    return item_delete(PLATFORM, TYPE, channel_pk)


def toggle_channel(channel_pk: int):
    return item_toggle(PLATFORM, TYPE, channel_pk)
