"""Truth Social keywords live in public.monitor_targets
(platform='truthsocial', target_type='keyword').

One keyword = one row. No variants: whatever is added in the UI is stored as
a single `value`, and the collector searches each enabled row as its own term.

Same function names as before, so truthsocial_keyword_service.py and the router
keep working. "id" is now the row id (int). A non-numeric id is treated as a
keyword name, so an older cached UI page still works.
"""
from socialmon_backend.services.monitor_targets_service import (
    item_add,
    item_delete,
    item_list,
    item_toggle,
    item_update,
    list_targets,
)

PLATFORM = "truthsocial"
TYPE = "keyword"


def _resolve_id(topic_id):
    try:
        return int(topic_id)
    except (TypeError, ValueError):
        pass
    name = str(topic_id or "").strip().lower()
    for r in list_targets(PLATFORM, TYPE):
        if r["value"].lower() == name:
            return r["id"]
    return None


def list_topics():
    topics = [
        {
            "id": i["id"],
            "keyword": i["keyword"],
            "variants": [i["keyword"]],  # kept so the UI shape does not change
            "enabled": i["enabled"],
        }
        for i in item_list(PLATFORM, TYPE, field="keyword")
    ]
    topics.sort(key=lambda t: t["keyword"].lower())
    return topics


def enabled_topics() -> set[str]:
    return {t["keyword"] for t in list_topics() if t["enabled"] and t["keyword"]}


def add_topic(topic: str, variants: list[str] | None = None):
    return item_add(PLATFORM, TYPE, topic)  # variants ignored


def update_topic(topic_id, new_topic: str, variants: list[str] | None = None):
    row_id = _resolve_id(topic_id)
    if row_id is None:
        return False
    return item_update(PLATFORM, TYPE, row_id, new_topic)


def delete_topic(topic_id):
    row_id = _resolve_id(topic_id)
    if row_id is not None:
        item_delete(PLATFORM, TYPE, row_id)
    return True


def toggle_topic(topic_id):
    row_id = _resolve_id(topic_id)
    if row_id is None:
        return False
    return item_toggle(PLATFORM, TYPE, row_id)