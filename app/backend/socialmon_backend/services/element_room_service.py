from socialmon_backend.services.element_config_service import (
    load_rooms,
    add_room,
    update_room,
    delete_room,
    toggle_room,
)


def get_rooms():
    rooms = []
    for r in sorted(load_rooms(), key=lambda r: r.get("room_name", "").lower()):
        if not isinstance(r.get("room_id"), int):
            continue
        mid = r.get("matrix_room_id", "") or ""
        alias = r.get("room_alias")
        if not alias and mid.startswith("#"):     # --all-rooms may store the alias as the ID
            alias = mid
        rooms.append({
            "id": r["room_id"],
            "room_name": r.get("room_name", ""),
            "room_alias": alias,
            "matrix_room_id": mid,
            "enabled": r.get("enabled", True),
        })
    from socialmon_backend.services.target_stats_service import attach_stats, key_keyword
    return attach_stats(rooms, "element_room", key_keyword("room_name"))


def create_room(room_name: str, matrix_room_id: str, room_alias: str | None = None):
    return add_room(room_name, matrix_room_id, room_alias)


def edit_room(room_pk: int, room_name: str, matrix_room_id: str, room_alias: str | None = None):
    return update_room(room_pk, room_name, matrix_room_id, room_alias)


def remove_room(room_pk: int):
    return delete_room(room_pk)


def enable_disable_room(room_pk: int):
    return toggle_room(room_pk)