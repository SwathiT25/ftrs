"""Weibo: central_run around the scraper run (real src.main.main with stubbed Apify/lock/summary writers)."""
import sys, os, tempfile, types
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _groupd_common import *
from unittest.mock import MagicMock
_ae = types.ModuleType("apify_client.errors")
for _n in ("ForbiddenError", "RateLimitError", "ServerError", "UnauthorizedError"):
    setattr(_ae, _n, type(_n, (Exception,), {}))
_ac = types.ModuleType("apify_client"); _ac.ApifyClient = MagicMock(); _ac.errors = _ae
sys.modules.update({"apify_client": _ac, "apify_client.errors": _ae, "msvcrt": MagicMock()})
sys.path.insert(0, str(SM_ROOT / "Weibo"))
import src.main as wm

check('src/main.py: @central_run("weibo", "weibo"', source_has(SM_ROOT / "Weibo/src/main.py", '@central_run("weibo", "weibo"'))
tmp = Path(tempfile.mkdtemp(prefix="weibo_run_"))
wm.LOG_PATH, wm.OUTPUT_PATH = tmp / "logs" / "scraper.log", tmp / "output" / "output.jsonl"
wm.RUN_SUMMARY_PATH, wm.BATCH_STATE_PATH, wm.LOCK_PATH = tmp / "rs.jsonl", tmp / "batch.json", tmp / "lock"
class NoLock:
    def __init__(self, p): pass
    def __enter__(self): return self
    def __exit__(self, *a): return False
wm.ProcessLock = NoLock
wm.ApifyClient = MagicMock()
wm.get_account_limits = lambda c: {"Status": "ok"}
wm.write_run_summary_to_db = lambda **k: None        # Weibo's own summary table is not under test
os.environ["APIFY_API_TOKEN"] = "x"; os.environ["BATCH_SIZE"] = "0"; os.environ.pop("DAILY_BUDGET_USD", None)
wm.load_dotenv = lambda *a, **k: None                # keep the test env
wm.OutputStore = MagicMock()
S = {"fail": set(), "boom": False}

def fake_process(client, entry, max_pages, store, run_logger):
    if S["boom"]:
        raise RuntimeError("weibo boom")          # unexpected error inside a keyword: counted as a failed keyword
    if entry["keyword"] in S["fail"]:
        raise wm.ActorRunError("actor failed") if hasattr(wm.ActorRunError, "__init__") else RuntimeError("actor failed")
    wm.logger.warning("soft warning for %s", entry["keyword"]) if entry["id"] == first_id else None
    return {"fetched": 10, "appended": 4, "skipped": 5, "rejected": 1, "write_failed": 0, "cost_usd": 0.0}
wm.process_keyword = fake_process
entries = [e for e in wm.load_keywords_from_db() if e["enabled"]]
n = len(entries); first_id = entries[0]["id"]
print("NOTE enabled weibo keywords in scratch DB:", n)
conn = db(); ids = []

def go(*argv):
    sys.argv = ["weibo", *argv]
    t0 = now_minus(3)
    try:
        wm.main(); exc = None
    except BaseException as e:   # noqa
        exc = e
    row = newest_run(conn, "weibo", t0)
    if row: ids.append(str(row[0]))
    return exc, row

exc, row = go()
check(f"success: SUCCESS, loaded={n}, processed={n}, collected={10*n}, saved={4*n}, dup={5*n} {row[1:8] if row else row}",
      exc is None and row and row[1] == "SUCCESS" and row[2:7] == (n, n, 10 * n, 4 * n, 5 * n), str(row))
ents = entries_for(conn, row[0])
check("WARNING from the module logger reached platform_log_entries", any(l == "WARNING" and "soft warning" in m for l, m in ents), str(ents[:5]))
check("structured run_logger lines ([EXECUTION]/[SUMMARY]) mirrored too (non-propagating logger)",
      any("[EXECUTION] Weibo scraper started" in m for _l, m in ents) and any("[SUMMARY]" in m for _l, m in ents))
S["fail"] = {entries[0]["keyword"]}
exc, row = go()
check(f"one keyword failed -> PARTIAL, errors=1 {row[1:8] if row else row}", exc is None and row and row[1] == "PARTIAL" and row[7] == 1)
ents = entries_for(conn, row[0])
check("ERROR line reached the central log", any(l == "ERROR" for l, _m in ents), str(ents[:6]))
S["fail"] = set()
orig_load = wm.load_keywords_from_db
wm.load_keywords_from_db = lambda: (_ for _ in ()).throw(wm.ConfigError("db down"))
exc, row = go()
check("startup failure (sys.exit(1)) propagates and run FAILED", isinstance(exc, SystemExit) and exc.code == 1 and row and row[1] == "FAILED", f"{exc!r} {row}")
wm.load_keywords_from_db = orig_load
def crash(*a, **k): raise ValueError("outer crash")
wm.get_account_limits = crash
exc, row = go()
check("unexpected crash propagates unchanged and run FAILED", isinstance(exc, ValueError) and str(exc) == "outer crash" and row and row[1] == "FAILED", f"{exc!r} {row}")
txt = monthly_file_text("Weibo", "weibo")
check("monthly file Weibo/logs/weibo_YYYY-MM.log under temp root", "soft warning" in txt)
cur = conn.cursor(); cur.execute("SELECT DISTINCT platform FROM platform_log_entries WHERE run_id::text = ANY(%s)", (ids,))
check("platform column = weibo", [r[0] for r in cur.fetchall()] == ["weibo"])
cleanup(conn, ids)
import shutil; shutil.rmtree(tmp, ignore_errors=True)
finish()
