"""Element rooms live in public.monitor_targets (platform='element',
target_type='channel'); the collector reads the same rows.

Row mapping: value = room_name, external_id = matrix_room_id (!id or #alias),
group_name = homeserver domain (from the alias, else 'general'),
extra.room_alias = room alias.

Same function names and return shapes as the old rooms.json version: rooms are
{room_id, enabled, room_name, matrix_room_id[, room_alias]}; "room_id" is
monitor_targets.id (the API exposes it as "id").
"""
from socialmon_backend.services.monitor_targets_service import (
    entity_add,
    entity_list,
    entity_update,
    item_delete,
    item_toggle,
)

PLATFORM = "element"
TYPE = "channel"


def _clean(value) -> str:
    return str(value or "").strip()


def _valid_matrix_id(value: str) -> bool:
    """Matrix room ID (!id:server) or alias (#alias:server)."""
    return value[:1] in ("!", "#") and len(value) > 1 and not any(c.isspace() for c in value)


def _homeserver(room_alias: str, matrix_room_id: str) -> str | None:
    for candidate in (room_alias, matrix_room_id):
        if ":" in candidate:
            return candidate.split(":", 1)[1] or None
    return None


def load_rooms() -> list[dict]:
    rooms = []
    for r in entity_list(PLATFORM, TYPE, with_meta=True):
        room = {
            "room_id": r["id"],
            "enabled": r["enabled"],
            "room_name": r["value"],
            "matrix_room_id": r["external_id"],
        }
        alias = (r["extra"] or {}).get("room_alias")
        if alias:
            room["room_alias"] = alias
        rooms.append(room)
    return rooms


def _duplicate(room_name: str, matrix_room_id: str, ignore_id: int | None = None) -> bool:
    for r in entity_list(PLATFORM, TYPE):
        if r["id"] == ignore_id:
            continue
        if r["external_id"] == matrix_room_id or r["value"].lower() == room_name.lower():
            return True
    return False


def add_room(room_name: str, matrix_room_id: str, room_alias: str | None = None):
    room_name, matrix_room_id, room_alias = _clean(room_name), _clean(matrix_room_id), _clean(room_alias)
    if not room_name or not _valid_matrix_id(matrix_room_id):
        return False
    if _duplicate(room_name, matrix_room_id):
        return False
    return entity_add(
        PLATFORM, TYPE, room_name,
        external_id=matrix_room_id, dedupe_on="external_id",
        group_name=_homeserver(room_alias, matrix_room_id),
        extra={"room_alias": room_alias} if room_alias else None,
    )


def update_room(room_pk: int, room_name: str, matrix_room_id: str, room_alias: str | None = None):
    room_name, matrix_room_id, room_alias = _clean(room_name), _clean(matrix_room_id), _clean(room_alias)
    if not room_name or not _valid_matrix_id(matrix_room_id):
        return False
    if _duplicate(room_name, matrix_room_id, ignore_id=room_pk):
        return False
    return entity_update(
        PLATFORM, TYPE, room_pk, room_name,
        external_id=matrix_room_id, dedupe_on="external_id",
        group_name=_homeserver(room_alias, matrix_room_id),
        # empty alias removes room_alias (as the old code popped the key)
        extra_patch={"room_alias": room_alias or None},
    )


def delete_room(room_pk: int):
    return item_delete(PLATFORM, TYPE, room_pk, strict=True)


def toggle_room(room_pk: int):
    return item_toggle(PLATFORM, TYPE, room_pk)
