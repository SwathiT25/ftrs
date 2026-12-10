from socialmon_backend.services.baidu_image_config_service import (
    load_keywords,
    add_keyword,
    update_keyword,
    delete_keyword,
    toggle_keyword,
)
from socialmon_backend.services.target_stats_service import attach_stats, key_keyword


def get_keywords():
    # Collection stats per keyword (total posts, latest post, last run).
    return attach_stats(_get_keywords(), "baidu_image_keyword", key_keyword())


def _get_keywords():
    # Expose "group" to the UI (same field name Reddit / Baidu Video use); stored as "category".
    return [
        {
            "id": k["id"],
            "keyword": k["keyword"],
            "group": k.get("category", "general"),
            "enabled": k.get("enabled", True),
        }
        for k in sorted(load_keywords(), key=lambda k: k["keyword"].lower())
    ]


def create_keyword(keyword: str, group: str = "general"):
    return add_keyword(keyword, group)


def edit_keyword(keyword_id: int, keyword: str, group: str | None = None):
    return update_keyword(keyword_id, keyword, group)


def remove_keyword(keyword_id: int):
    return delete_keyword(keyword_id)


def enable_disable_keyword(keyword_id: int):
    return toggle_keyword(keyword_id)
