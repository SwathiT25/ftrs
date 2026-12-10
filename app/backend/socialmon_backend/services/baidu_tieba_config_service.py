"""Baidu Tieba keywords now live in public.monitor_targets (platform='baidu_tieba', target_type='keyword').

Same function names and return shapes as the old config.json version: items are
{id, keyword, category, enabled}, where "category" is the row's group_name
("general" when it is NULL). The Apify settings in config.json are no longer
touched by this service.
"""
from socialmon_backend.services.monitor_targets_service import (
    item_add,
    item_delete,
    item_list,
    item_toggle,
    item_update,
)

PLATFORM = "baidu_tieba"
TYPE = "keyword"


def _norm_group(group: str | None) -> str | None:
    g = (group or "").strip().lower()
    return g or None


def load_keywords():
    items = item_list(PLATFORM, TYPE, field="keyword", group_field="category")
    return items


def enabled_keywords() -> set[str]:
    return {i["keyword"] for i in load_keywords() if i["enabled"] and i["keyword"]}


def add_keyword(keyword: str, group: str = "general"):
    return item_add(PLATFORM, TYPE, keyword, _norm_group(group) or "general")


def update_keyword(keyword_id: int, new_keyword: str, group: str | None = None):
    # group=None / "" leaves the existing group untouched (as the old code did).
    return item_update(PLATFORM, TYPE, keyword_id, new_keyword, _norm_group(group))


def delete_keyword(keyword_id: int):
    return item_delete(PLATFORM, TYPE, keyword_id)


def toggle_keyword(keyword_id: int):
    return item_toggle(PLATFORM, TYPE, keyword_id)


def list_forums() -> list[dict]:
    """Baidu Tieba forums (target_type='forum'). Not managed by the UI; the
    scraper reads them. Never touched by the keyword functions above."""
    return item_list(PLATFORM, "forum", field="forum")


def describe_source() -> dict:
    """Used by GET /keywords/debug: where the keywords come from and how many there are."""
    kws = load_keywords()
    return {
        "source": "public.monitor_targets (platform='baidu_tieba')",
        "keywords_total": len(kws),
        "keywords_enabled": sum(1 for k in kws if k["enabled"]),
        "forums_total": len(list_forums()),
    }
