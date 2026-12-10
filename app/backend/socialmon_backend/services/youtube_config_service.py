"""YouTube keywords & channels backed by public.monitor_targets."""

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

PLATFORM = "youtube"


def load_keywords():
    return {
        "keywords": item_list(
            PLATFORM, "keyword", field="keyword", sort_alpha=True
        )
    }


def save_keywords(_data):
    return None


def add_keyword(keyword: str):
    return item_add(PLATFORM, "keyword", keyword)


def update_keyword(keyword_id: int, new_keyword: str):
    return item_update(PLATFORM, "keyword", keyword_id, new_keyword)


def delete_keyword(keyword_id: int):
    return item_delete(PLATFORM, "keyword", keyword_id)


def toggle_keyword(keyword_id: int):
    return item_toggle(PLATFORM, "keyword", keyword_id)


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
            for row in entity_list(PLATFORM, "channel")
        ]
    }


def save_channels(_data):
    return None


def add_channel(name: str, url: str, channel_id: str):
    return entity_add(
        PLATFORM,
        "channel",
        name,
        url=url,
        external_id=channel_id,
        dedupe_on="value",
    )


def update_channel(
    channel_id: int,
    name: str,
    url: str,
    youtube_channel_id: str,
):
    return entity_update(
        PLATFORM,
        "channel",
        channel_id,
        name,
        url=url,
        external_id=youtube_channel_id,
        dedupe_on="value",
    )


def delete_channel(channel_id: int):
    return item_delete(PLATFORM, "channel", channel_id)


def toggle_channel(channel_id: int):
    return item_toggle(PLATFORM, "channel", channel_id)
