"""Element: rooms come from monitor_targets (element/channel) instead of config/rooms.json."""
import sys, os, json, types
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _groupd_common import *
from unittest.mock import MagicMock, patch
for m in ("playwright", "playwright.sync_api", "pywinauto", "pywinauto.application"):
    sys.modules.setdefault(m, MagicMock())
K = SM_ROOT / "element" / "kashmirfight"
sys.path.insert(0, str(K / "src"))
import target_store, room_targets
ref = ref_json("element/kashmirfight/config/rooms.json")["rooms"]
rooms = room_targets.load_rooms()
check(f"rooms loaded ({len(rooms)}; file has {len(ref)})", len(rooms) == len(ref) > 0)
check("same room names in the same order", [r["room_name"] for r in rooms] == [r["room_name"] for r in ref])
check("matrix_room_id identical", [r["matrix_room_id"] for r in rooms] == [r.get("matrix_room_id") for r in ref])
check("room_alias identical (only set when present)", [r.get("room_alias") for r in rooms] == [r.get("room_alias") for r in ref])
check("enabled flags identical", [r["enabled"] for r in rooms] == [r.get("enabled", True) for r in ref])
check("room dicts have the keys the collectors use", all({"room_id", "enabled", "room_name", "matrix_room_id"} <= set(r) for r in rooms))

import collect, main as emain
check("collect.load_rooms / main.load_rooms use room_targets", collect.load_rooms() == rooms and emain.load_rooms() == rooms)
class A: room_name = None; matrix_room_id = None; source = "auto"
resolved = collect.resolve_rooms(A)
check("collect.resolve_rooms(no args) = every enabled room with a valid Matrix id/alias",
      [r["room_name"] for r in resolved] == [r["room_name"] for r in ref if r.get("enabled", True)
                                             and str(r.get("matrix_room_id", ""))[:1] in "!#"], str([r["room_name"] for r in resolved]))
class B(A): room_name = "KashmirFight"
check("collect.resolve_rooms(--room-name KashmirFight) finds the configured room",
      collect.resolve_rooms(B)[0]["matrix_room_id"] == next(r["matrix_room_id"] for r in ref if r["room_name"] == "KashmirFight"))
# register_selected_room no longer writes any file; persistence goes through room_targets.persist_room
for mod in (collect, emain):
    with patch.object(mod.room_targets, "persist_room") as p:
        room = mod.register_selected_room("Brand New Room", [dict(r) for r in rooms], "!newroom:matrix.org")
    check(f"{mod.__name__}.register_selected_room persists via monitor_targets only", p.call_count == 1 and room["matrix_room_id"] == "!newroom:matrix.org")
    check(f"{mod.__name__}: rooms.json no longer referenced", not hasattr(mod, "ROOMS_FILE"))
# persist_room against the scratch DB (own row, removed afterwards)
conn = db(); cur = conn.cursor()
name = "ZZ central test room"
try:
    room_targets.persist_room(name, "#zz-test:example.org")
    cur.execute("SELECT external_id, group_name, enabled, extra FROM monitor_targets WHERE platform='element' AND value=%s", (name,))
    row = cur.fetchone()
    check(f"persist_room inserts a row {row}", row == ("#zz-test:example.org", "example.org", True, {"room_alias": "#zz-test:example.org"}))
    room_targets.persist_room(name, "!other:example.org")        # existing row with an id is left alone
    cur.execute("SELECT count(*), max(external_id) FROM monitor_targets WHERE platform='element' AND value=%s", (name,))
    check("persist_room is idempotent / never overwrites an existing id", cur.fetchone() == (1, "#zz-test:example.org"))
finally:
    cur.execute("DELETE FROM monitor_targets WHERE platform='element' AND value=%s", (name,))
os.environ["DB_PORT"] = "1"
try:
    room_targets.load_rooms(); ok = False
except target_store.TargetStoreError:
    ok = True
check("load_rooms fails closed when the DB is unreachable", ok)
finish()
