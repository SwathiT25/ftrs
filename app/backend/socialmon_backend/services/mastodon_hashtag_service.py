from socialmon_backend.services.mastodon_config_service import (
    load_hashtags,
    add_hashtag,
    update_hashtag,
    delete_hashtag,
    toggle_hashtag,
)
from socialmon_backend.services.target_stats_service import attach_stats, key_handle


def get_hashtags():

    return attach_stats(load_hashtags(), "mastodon_hashtag", key_handle("keyword"))

def create_hashtag(keyword: str):

    return add_hashtag(keyword)

def edit_hashtag(
    hashtag_id: int,
    keyword: str,
):

    return update_hashtag(
        hashtag_id,
        keyword,
    )

def remove_hashtag(
    hashtag_id: int,
):

    return delete_hashtag(
        hashtag_id
    )

def enable_disable_hashtag(
    hashtag_id: int,
):

    return toggle_hashtag(
        hashtag_id
    )
