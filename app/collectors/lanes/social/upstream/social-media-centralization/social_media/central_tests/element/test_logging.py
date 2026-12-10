"""Element: central_run around collect.main() (stubbed browser/archive) - success, partial, failed, crash."""
import sys, os, types, tempfile, logging
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _groupd_common import *
from unittest.mock import MagicMock
for m in ("playwright", "playwright.sync_api", "pywinauto", "pywinauto.application"):
    sys.modules.setdefault(m, MagicMock())
K = SM_ROOT / "element" / "kashmirfight"
sys.path.insert(0, str(K / "src"))
check('collect.py: @central_run("element", "element_collector"', source_has(K / "src" / "collect.py", '@central_run("element", "element_collector"'))
check('main.py: @central_run("element", "element_main_collect"', source_has(K / "src" / "main.py", '@central_run("element", "element_main_collect"'))

S = {"fail_rooms": set(), "boom": False}
class FakeWeb:
    def __init__(self, **k): pass
    def start(self): return self
    def goto_room(self, ref): pass
    def close(self): pass
fake_ui = types.ModuleType("element_web_ui"); fake_ui.ElementWeb = FakeWeb
sys.modules["element_web_ui"] = fake_ui
import collect
tmp = Path(tempfile.mkdtemp(prefix="el_run_")); collect.ROOT = tmp
class FakeRunLog:
    run_id = 1; rows_added = 0; rows_enriched = 0
    def __init__(self, *a, **k): pass
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def room_ok(self, n, a=0): pass
    def room_failed(self, n, e): pass
class FakeStore:
    def __init__(self, **k): pass
def fake_collect(web, ms, il, room, store, run_log):
    if S["boom"]:
        raise KeyError("fatal")           # caught per room by main()
    if room["room_name"] in S["fail_rooms"]:
        raise RuntimeError(f"room {room['room_name']} failed")
    logging.getLogger("collect").warning("soft warning in %s", room["room_name"])
    run_log.rows_added += 2
    return 10, 2
collect.PipelineRunLogger, collect.ArchiveStore, collect.collect = FakeRunLog, FakeStore, fake_collect
conn = db(); ids = []

def go(*argv):
    sys.argv = ["collect.py", *argv]
    t0 = now_minus(3)
    try:
        collect.main(); exc = None
    except BaseException as e:   # noqa
        exc = e
    row = newest_run(conn, "element", t0)
    if row: ids.append(str(row[0]))
    return exc, row

exc, row = go()
n_rooms = len([r for r in collect.resolve_rooms(type("A", (), dict(room_name=None, matrix_room_id=None, source="auto"))())])
check(f"success: SUCCESS, loaded={n_rooms}, processed={n_rooms}, saved={2 * n_rooms}  {row[1:8] if row else row}",
      exc is None and row and row[1] == "SUCCESS" and row[2:7] == (n_rooms, n_rooms, 2 * n_rooms, 2 * n_rooms, 0), str(row))
ents = entries_for(conn, row[0])
check("WARNING from the collector logger reached platform_log_entries", any(l == "WARNING" and "soft warning" in m for l, m in ents), str(ents[:5]))
check("console/run.log handlers still installed (setup_logging not a no-op)",
      (tmp / "logs" / "run.log").exists() and "soft warning" in (tmp / "logs" / "run.log").read_text())
first = collect.resolve_rooms(type("A", (), dict(room_name=None, matrix_room_id=None, source="auto"))())[0]["room_name"]
S["fail_rooms"] = {first}
exc, row = go()
check(f"one room failed -> PARTIAL, errors=1 {row[1:8] if row else row}", row and row[1] == "PARTIAL" and row[7] == 1)
check("ERROR line (room failed) reached the central log", any(l == "ERROR" and "failed" in m for l, m in entries_for(conn, row[0])))
S["boom"] = True
exc, row = go()
check(f"all rooms failed -> FAILED and sys.exit(1) propagates {exc!r}", isinstance(exc, SystemExit) and exc.code == 1 and row and row[1] == "FAILED", f"{exc!r} {row}")
S["boom"] = False
import room_targets, target_store
orig = collect.load_rooms
def bad(): raise target_store.TargetStoreError("targets down")
collect.load_rooms = bad
exc, row = go()
check("monitor_targets unreachable -> collector exits 1 (no file fallback), run FAILED", isinstance(exc, SystemExit) and row and row[1] == "FAILED", f"{exc!r} {row}")
collect.load_rooms = orig
txt = monthly_file_text("element", "element")
check("monthly file element/logs/element_YYYY-MM.log under temp root", "soft warning" in txt)
cur = conn.cursor(); cur.execute("SELECT DISTINCT platform FROM platform_log_entries WHERE run_id::text = ANY(%s)", (ids,))
check("platform column = element", [r[0] for r in cur.fetchall()] == ["element"])
cleanup(conn, ids)
import shutil; shutil.rmtree(tmp, ignore_errors=True)
finish()
