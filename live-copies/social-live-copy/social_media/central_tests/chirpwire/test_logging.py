"""ChirpWire: central_run around run_once.main() (real main, stubbed network/lock/DB writers)."""
import sys, os, tempfile, types, logging
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _groupd_common import *
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_targets import install_psycopg_shim
install_psycopg_shim()
fl = types.ModuleType("filelock")
class Timeout(Exception): pass
class FileLock:
    busy = False
    def __init__(self, *a, **k): pass
    def __enter__(self):
        if FileLock.busy: raise Timeout()
        return self
    def __exit__(self, *a): return False
fl.FileLock, fl.Timeout = FileLock, Timeout
sys.modules["filelock"] = fl
sys.path.insert(0, str(SM_ROOT / "ChirpWire"))
tmp = Path(tempfile.mkdtemp(prefix="cw_run_"))
import chirpwire_collector.logging_setup as ls
import chirpwire_collector.config as cwc
ls.LOG_DIR = tmp / "logs"; cwc.OUTPUT_DIR = tmp / "output"
import run_once as ro
check('run_once.py: central_run("chirpwire", "chirpwire"', source_has(SM_ROOT / "ChirpWire/run_once.py", 'central_run("chirpwire", "chirpwire"'))
ro.LOCK_PATH = tmp / "logs" / "run_once.lock"
S = {"err_tags": set(), "boom": False}
class FakeClient:
    def __init__(self, *a, **k): pass
    def __enter__(self): return self
    def __exit__(self, *a): return False
ro.ChirpWireClient = FakeClient
ro.load_env = lambda: None
ro.write_summary_to_db = lambda s: None            # chirpwire_pipeline_runs is not under test
def fake_run_all(client, hashtags):
    if S["boom"]:
        raise ValueError("chirp boom")
    out = []
    for h in hashtags:
        bad = h.tag in S["err_tags"]
        logging.getLogger("chirpwire.collector").log(logging.ERROR if bad else logging.WARNING, "%s #%s", "failed" if bad else "soft warning", h.tag)
        out.append({"id": h.id, "tag": h.tag, "fetched": 8, "written": 3, "duplicates": 5, "pages": 1,
                    "error": "x" if bad else None, "duration_s": 0.1, "stop_reason": None})
    return out
ro.run_all = fake_run_all
n = len(ro.load_hashtags())
tags = [h.tag for h in ro.load_hashtags()]
print("NOTE hashtags loaded from DB:", n)
conn = db(); ids = []

def go(*argv):
    sys.argv = ["run_once.py", *argv]
    t0 = now_minus(3)
    try:
        rc, exc = ro.main(), None
    except BaseException as e:   # noqa
        rc, exc = None, e
    row = newest_run(conn, "chirpwire", t0)
    if row: ids.append(str(row[0]))
    return rc, exc, row

rc, exc, row = go()
check(f"success: rc=0, SUCCESS, loaded={n} processed={n} collected={8*n} saved={3*n} dup={5*n} {row[1:8] if row else row}",
      rc == 0 and row and row[1] == "SUCCESS" and row[2:7] == (n, n, 8 * n, 3 * n, 5 * n), f"{rc} {row}")
ents = entries_for(conn, row[0])
check("WARNING from the 'chirpwire.*' logger reached platform_log_entries (propagates to root)", any(l == "WARNING" and "soft warning" in m for l, m in ents), str(ents[:4]))
S["err_tags"] = {tags[0]}
rc, exc, row = go()
check(f"one hashtag error -> PARTIAL, errors>=1, rc=1 {row[1:8] if row else row}", rc == 1 and row and row[1] == "PARTIAL" and row[7] >= 1)
check("ERROR line reached the central log", any(l == "ERROR" for l, _m in entries_for(conn, row[0])))
S["err_tags"] = set(tags)
rc, exc, row = go()
check("every hashtag failed -> FAILED", row and row[1] == "FAILED", str(row))
S["err_tags"] = set(); S["boom"] = True
rc, exc, row = go()
check("crash: ValueError propagates unchanged, run FAILED", isinstance(exc, ValueError) and str(exc) == "chirp boom" and row and row[1] == "FAILED", f"{exc!r} {row}")
S["boom"] = False
FileLock.busy = True
rc, exc, row = go()
check("another run in progress -> exit 0 and run recorded as SKIPPED", rc == 0 and row and row[1] == "SKIPPED", f"{rc} {row}")
FileLock.busy = False
before = {str(r[0]) for r in runs_for(conn, "chirpwire", now_minus(600))}
sys.argv = ["run_once.py", "--dry-run"]
ro.DRY_RUN_OUTPUT_DIR = tmp / "dry_out"; ro.DRY_RUN_LOG_DIR = tmp / "dry_logs"
class FixtureClient2(FakeClient):
    pass
ro.FixtureClient = FixtureClient2
try:
    ro.main()
except BaseException:   # noqa
    pass
after = {str(r[0]) for r in runs_for(conn, "chirpwire", now_minus(600))}
check("--dry-run (fixture replay) is NOT recorded centrally", after == before, str(after - before))
txt = monthly_file_text("ChirpWire", "chirpwire")
check("monthly file ChirpWire/logs/chirpwire_YYYY-MM.log under temp root", "soft warning" in txt)
cur = conn.cursor(); cur.execute("SELECT DISTINCT platform FROM platform_log_entries WHERE run_id::text = ANY(%s)", (ids,))
check("platform column = chirpwire", [r[0] for r in cur.fetchall()] == ["chirpwire"])
cleanup(conn, ids)
import shutil; shutil.rmtree(tmp, ignore_errors=True)
finish()
