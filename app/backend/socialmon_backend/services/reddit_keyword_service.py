from socialmon_backend.services.reddit_config_service import (
    load_keywords,
    add_keyword,
    update_keyword,
    delete_keyword,
    toggle_keyword,
    load_hashtags,
    add_hashtag,
    update_hashtag,
    delete_hashtag,
    toggle_hashtag,
)


# ── keywords ──────────────────────────────────────────────────
def get_keywords():
    data = load_keywords()
    return data["keywords"]


def create_keyword(keyword: str, group: str = "general"):
    return add_keyword(keyword, group)


def edit_keyword(keyword_id: int, keyword: str):
    return update_keyword(keyword_id, keyword)


def remove_keyword(keyword_id: int):
    return delete_keyword(keyword_id)


def enable_disable_keyword(keyword_id: int):
    return toggle_keyword(keyword_id)


# ── hashtags ──────────────────────────────────────────────────
def get_hashtags():
    data = load_hashtags()
    return data["hashtags"]


def create_hashtag(hashtag: str):
    return add_hashtag(hashtag)


def edit_hashtag(hashtag_id: int, hashtag: str):
    return update_hashtag(hashtag_id, hashtag)


def remove_hashtag(hashtag_id: int):
    return delete_hashtag(hashtag_id)


def enable_disable_hashtag(hashtag_id: int):
    return toggle_hashtag(hashtag_id)
