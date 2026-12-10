from socialmon_backend.services.instagram_config_service import (
    load_hashtags,
    add_hashtag,
    update_hashtag,
    delete_hashtag,
    toggle_hashtag,
)


def get_hashtags():

    data = load_hashtags()

    return data["hashtags"]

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
