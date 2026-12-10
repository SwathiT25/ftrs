from socialmon_backend.services.youtube_config_service import (
    load_channels,
    add_channel,
    update_channel,
    delete_channel,
    toggle_channel,
)


def get_channels():

    data = load_channels()

    return data["channels"]


def create_channel(
    name: str,
    url: str,
    channel_id: str,
):

    return add_channel(
        name,
        url,
        channel_id,
    )


def edit_channel(
    id: int,
    name: str,
    url: str,
    channel_id: str,
):

    return update_channel(
        id,
        name,
        url,
        channel_id,
    )


def remove_channel(
    id: int,
):

    return delete_channel(id)


def enable_disable_channel(
    id: int,
):

    return toggle_channel(id)