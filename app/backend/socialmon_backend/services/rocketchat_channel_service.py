from socialmon_backend.services.rocketchat_config_service import (
    load_channels,
    add_channel,
    update_channel,
    delete_channel,
    toggle_channel,
)


from socialmon_backend.services.target_stats_service import attach_stats, key_channel_name_or_id


def get_channels():
    rows = [
        {
            "id": c["id"],
            "name": c["name"],
            "channel_id": c["channel_id"],
            "enabled": c.get("enabled", True),
        }
        for c in sorted(load_channels(), key=lambda c: c["name"].lower())
    ]
    return attach_stats(rows, "rocketchat_channel", key_channel_name_or_id)


def create_channel(name: str, channel_id: str):
    return add_channel(name, channel_id)


def edit_channel(channel_pk: int, name: str, channel_id: str):
    return update_channel(channel_pk, name, channel_id)


def remove_channel(channel_pk: int):
    return delete_channel(channel_pk)


def enable_disable_channel(channel_pk: int):
    return toggle_channel(channel_pk)