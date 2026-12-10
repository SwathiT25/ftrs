from socialmon_backend.services.truthsocial_config_service import (
    list_topics,
    add_topic,
    update_topic,
    delete_topic,
    toggle_topic,
)
from socialmon_backend.services.target_stats_service import attach_stats, key_keyword


def get_keywords():
    return attach_stats(list_topics(), "truthsocial_keyword", key_keyword())


def create_keyword(keyword: str, variants: list[str] | None = None):
    return add_topic(keyword, variants or [])


def edit_keyword(keyword_id: str, keyword: str, variants: list[str] | None = None):
    return update_topic(keyword_id, keyword, variants or [])


def remove_keyword(keyword_id: str):
    return delete_topic(keyword_id)


def enable_disable_keyword(keyword_id: str):
    return toggle_topic(keyword_id)
