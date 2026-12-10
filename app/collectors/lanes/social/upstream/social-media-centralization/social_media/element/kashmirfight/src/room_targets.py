"""Element rooms come from PostgreSQL public.monitor_targets (platform "element", type "channel").

Row mapping (same structure config/rooms.json had):
  value -> room_name, external_id -> matrix_room_id, extra.room_alias -> room_alias,
  enabled -> enabled, id -> room_id.
There is no file fallback: a DB problem raises TargetStoreError.
"""
import json
import sys
from pathlib import Path

_SOCIAL_MEDIA_ROOT = str(Path(__file__).resolve().parents[2])   # social_media/ -> target_store, central_logging
if _SOCIAL_MEDIA_ROOT not in sys.path:
    sys.path.append(_SOCIAL_MEDIA_ROOT)

from target_store import TargetStoreError, _connect, load_target_rows  # noqa: E402

try:  # DB_* for target_store / central logging when started outside the launcher's environment
    from dotenv import load_dotenv
    load_dotenv(Path(Path(__file__).resolve().parents[2]) / ".env", override=False)
except Exception:  # pragma: no cover
    pass

PLATFORM, TARGET_TYPE = "element", "channel"


def load_rooms():
    """All room rows (enabled and disabled), in (sort_order, id) order, as room dicts."""
    rooms = []
    for row in load_target_rows(PLATFORM, TARGET_TYPE, enabled_only=False):
        room = {"room_id": row["id"], "enabled": bool(row["enabled"]), "room_name": row["value"],
                "matrix_room_id": row["external_id"]}
        alias = (row["extra"] or {}).get("room_alias")
        if alias:
            room["room_alias"] = alias
        rooms.append(room)
    return rooms


def persist_room(name, matrix_ref):
    """Register a newly selected/discovered room (or complete a row that has no Matrix ID yet)."""
    domain = matrix_ref.split(":", 1)[1] if ":" in matrix_ref else ""
    conn = _connect()
    try:
        with conn, conn.cursor() as cur:
            cur.execute(
                "SELECT id, external_id FROM public.monitor_targets "
                "WHERE platform=%s AND target_type=%s AND lower(value)=lower(%s) ORDER BY id LIMIT 1",
                (PLATFORM, TARGET_TYPE, name))
            row = cur.fetchone()
            if row:
                if not row[1]:
                    cur.execute("UPDATE public.monitor_targets SET external_id=%s, updated_at=now() "
                                "WHERE id=%s", (matrix_ref, row[0]))
                return
            extra = json.dumps({"room_alias": matrix_ref} if matrix_ref.startswith("#") else {})
            cur.execute(
                "INSERT INTO public.monitor_targets "
                "(platform, target_type, value, external_id, group_name, enabled, sort_order, extra) "
                "VALUES (%s,%s,%s,%s,%s,TRUE,0,%s::jsonb)",
                (PLATFORM, TARGET_TYPE, name, matrix_ref, domain or "general", extra))
    finally:
        conn.close()
