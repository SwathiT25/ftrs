from socialmon_backend.services.tiktok_config_service import (
    load_keyword_entries,
    add_keyword,
    update_keyword,
    delete_keyword,
    toggle_keyword,
)
from socialmon_backend.services.target_stats_service import attach_stats, key_keyword


def get_keywords():

    return attach_stats(load_keyword_entries(), "tiktok_keyword", key_keyword())

def create_keyword(keyword: str):

    return add_keyword(keyword)

def edit_keyword(
    keyword_id: int,
    keyword: str,
):

    return update_keyword(
        keyword_id,
        keyword,
    )

def remove_keyword(
    keyword_id: int,
):

    return delete_keyword(
        keyword_id
    )

def enable_disable_keyword(
    keyword_id: int,
):

    return toggle_keyword(
        keyword_id
    )
