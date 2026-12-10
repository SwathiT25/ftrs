"""Official_Twitter: central_run('twitter') around run_daily.run() with the repo's own FakeClient (no network)."""
import sys, os, tempfile, types, logging
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _groupd_common import *
from unittest.mock import MagicMock
OT = SM_ROOT / "Official_Twitter"
sys.path.insert(0, str(OT))
sys.modules["pytest"] = MagicMock()                       # tests/conftest.py imports pytest for its fixtures
sys.path.insert(0, str(OT / "tests"))
import conftest as ct                                      # FakeClient + Settings usage
from src.config import Settings
import src.run_daily as rd

check('run_daily.py: @central_run("twitter", "x_monitor_daily"', source_has(OT / "src/run_daily.py", '@central_run("twitter", "x_monitor_daily"'))
conn = db(); ids = []

def settings(tmp, names):
    return Settings(usernames=names, outputs={"sqlite": True, "postgres": False, "json": True},
                    sqlite_path=tmp / "x_monitor.db", json_dir=tmp / "json", log_dir=tmp / "logs", bearer_token="test-token")

def go(tmp, names, client, **kw):
    t0 = now_minus(3)
    try:
        rc, exc = rd.run(settings(tmp, names), client=client, **kw), None
    except BaseException as e:   # noqa
        rc, exc = None, e
    row = newest_run(conn, "twitter", t0)
    if row: ids.append(str(row[0]))
    return rc, exc, row

tmp = Path(tempfile.mkdtemp(prefix="ot_run_"))
c = ct.FakeClient(); c.add_user("1", "alice"); c.add_post("1", "100"); c.add_post("1", "101"); c.add_user("2", "bob"); c.add_post("2", "200")
rc, exc, row = go(tmp, ["alice", "bob"], c)
check(f"success: rc=0, SUCCESS {row[1:8] if row else row}", rc == 0 and row and row[1] == "SUCCESS", f"{rc} {exc!r} {row}")
check("counters: loaded=2 processed=2 saved=3 (posts) errors=0", row[2] == 2 and row[3] == 2 and row[5] == 3 and row[7] == 0, str(row))
ents = entries_for(conn, row[0])
check("INFO lines of the run reached platform_log_entries (x_monitor logger via root)", any("started" in m for _l, m in ents) and any("finished" in m for _l, m in ents), str(ents[:5]))

tmp2 = Path(tempfile.mkdtemp(prefix="ot_run_"))
c2 = ct.FakeClient()
for i in (1, 2, 3):
    c2.add_user(str(i), f"acct{i}"); c2.add_post(str(i), str(100 + i))
orig_get = c2.get
def get(path, params=None):          # account 2's timeline fails (HTTP 404) -> error for that account only
    if path.endswith("/tweets") and path.split("/")[2] == "2":
        raise rd.XApiError(f"HTTP 404 on {path}: Not Found", 404)
    return orig_get(path, params)
c2.get = get
rc, exc, row = go(tmp2, ["acct1", "acct2", "acct3"], c2)
check(f"one account failed -> rc=1, PARTIAL, errors=1 {row[1:8] if row else row}", rc == 1 and row and row[1] == "PARTIAL" and row[7] == 1, f"{rc} {exc!r} {row}")
check("counters: loaded=3 processed=3 saved=2", row[2] == 3 and row[3] == 3 and row[5] == 2, str(row))
ents = entries_for(conn, row[0])
check("ERROR line for the failed account reached the central log", any(l == "ERROR" and "acct2" in m for l, m in ents), str(ents[:8]))

tmp3 = Path(tempfile.mkdtemp(prefix="ot_run_"))
orig = rd.open_stores
rd.open_stores = lambda s: (_ for _ in ()).throw(RuntimeError("disk exploded"))
rc, exc, row = go(tmp3, ["alice"], ct.FakeClient())
check("crash: exception propagates unchanged, run FAILED", isinstance(exc, RuntimeError) and str(exc) == "disk exploded" and row and row[1] == "FAILED", f"{exc!r} {row}")
rd.open_stores = orig
s0 = settings(tmp3, ["alice"]); s0.bearer_token = ""
t0 = now_minus(3)
rc = rd.run(s0)                      # no token and no client -> exit code 2 before anything starts
row = newest_run(conn, "twitter", t0)
if row: ids.append(str(row[0]))
check("exit code 2 (no X_BEARER_TOKEN) -> run FAILED", rc == 2 and row and row[1] == "FAILED", f"{rc} {row}")
txt = monthly_file_text("Official_Twitter", "twitter")
check("monthly file Official_Twitter/logs/twitter_YYYY-MM.log under temp root", len(txt.splitlines()) > 3)
cur = conn.cursor(); cur.execute("SELECT DISTINCT platform FROM platform_log_entries WHERE run_id::text = ANY(%s)", (ids,))
check("platform column = twitter", [r[0] for r in cur.fetchall()] == ["twitter"])
cleanup(conn, ids)
import shutil
for t in (tmp, tmp2, tmp3): shutil.rmtree(t, ignore_errors=True)
finish()
