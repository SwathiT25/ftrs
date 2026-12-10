"""LinkedIn keywords & sources backed by public.monitor_targets."""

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

PLATFORM = "linkedin"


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


def load_sources():
    return {
        "sources": [
            {
                "id": row["id"],
                "name": row["value"],
                "url": row["url"],
                "enabled": row["enabled"],
            }
            for row in entity_list(PLATFORM, "source")
        ]
    }


def save_sources(_data):
    return None


def add_source(name: str, url: str):
    return entity_add(PLATFORM, "source", name, url=url, dedupe_on="value")


def update_source(source_id: int, name: str, url: str):
    return entity_update(
        PLATFORM, "source", source_id, name, url=url, dedupe_on="value"
    )


def delete_source(source_id: int):
    return item_delete(PLATFORM, "source", source_id)


def toggle_source(source_id: int):
    return item_toggle(PLATFORM, "source", source_id)
