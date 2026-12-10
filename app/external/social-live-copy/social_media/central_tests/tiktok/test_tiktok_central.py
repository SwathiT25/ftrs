"""python3 central_tests/tiktok/test_tiktok_central.py  (scratch DB 127.0.0.1:55432)"""
import json, os, sys, types, contextlib
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _groupa_common import *  # noqa

stub_modules("sqlalchemy", "httpx")
# minimal real-behaving stubs for packages that are not installed in this environment
class EDError(Exception):
    def __init__(self, status_code=500, detail="x"):
        super().__init__(detail); self.status_code, self.detail = status_code, detail
class EDClient:
    def __init__(self, token): pass
api = types.ModuleType("ensembledata.api"); api.EDClient, api.EDError = EDClient, EDError
pkg = types.ModuleType("ensembledata"); pkg.api = api
sys.modules.setdefault("ensembledata", pkg); sys.modules.setdefault("ensembledata.api", api)
if "filelock" not in sys.modules:
    try:
        import filelock  # noqa
    except ImportError:
        fl = types.ModuleType("filelock")
        class Timeout(Exception): pass
        class FileLock:
            def __init__(self, *a, **k): pass
            def __enter__(self): return self
            def __exit__(self, *a): return False
        fl.FileLock, fl.Timeout = FileLock, Timeout
        sys.modules["filelock"] = fl

TT = SM_ROOT / "tiktok"
sys.path.insert(0, str(TT))
from src import config_loader, main as tmain          # noqa: E402

# ---- (a) targets ----
ref = json.load(open(REF_ROOT / "tiktok" / "config" / "keywords.json", encoding="utf-8"))
exp_en = [k for k in ref if k["enabled"]]
got = config_loader.load_keywords("config/keywords.json")
ids = [i for i, _ in got]
check(all(isinstance(i, int) for i in ids) and len(set(ids)) == len(ids), "ids are unique ints")
check(len(got) == len(exp_en), f"enabled keyword count {len(got)} == config {len(exp_en)}")
check({k.casefold() for _, k in got} == {k["keyword"].strip().casefold() for k in exp_en}, "keyword set identical to config/keywords.json")
check(all(isinstance(t, tuple) and len(t) == 2 for t in got), "shape is [(id, keyword)] like before")
import target_store
orig = target_store.load_target_rows
def down(*a, **k): raise target_store.TargetStoreError("db down")
target_store.load_target_rows = down
try:
    config_loader.load_keywords("x"); err = None
except config_loader.ConfigError as e:
    err = e
check(err is not None, "DB outage -> ConfigError (fail closed, main() records a FAILED run)")
target_store.load_target_rows = orig

# ---- (b) drive main() with the scrape stubbed ----
os.environ["ENSEMBLEDATA_TOKEN"] = "fake"
tmain.load_keywords = lambda cfg: [(1, "kw1"), (2, "kw2"), (3, "kw3"), (4, "kw4")]
args = lambda extra=(): ["--logdir", str(Path(LOGS_ROOT) / "tt_logs"), "--outdir", str(Path(LOGS_ROOT) / "tt_out"), "--batch-size", "0", *extra]
tmain.load_existing_post_ids = lambda p: set()
import logging

def scrape_ok(**kw):
    logging.getLogger("tiktok_scraper.scraper").warning("stub scraper warning for %s", kw["keyword"])
    kw["pipeline_logger"].warning("stub legacy warning")
    return 5
tmain.scrape_keyword = scrape_ok
rc = tmain.main(args())
r = new_runs("tiktok")[-1]
check(rc == 0 and r["status"] == "SUCCESS", f"success run SUCCESS ({r['status']})")
check((r["targets_loaded"], r["targets_processed"], r["items_saved"]) == (4, 4, 20), f"counters loaded/processed/saved {(r['targets_loaded'], r['targets_processed'], r['items_saved'])}")
es = entries(r["run_id"]); msgs = " | ".join(e[1] for e in es)
check("TikTok keyword scraper run starting" in msgs, "scraper's own INFO lines (propagate=False logger) reach platform_log_entries")
check("stub scraper warning" in msgs and any(e[0] == "WARNING" for e in es), "scraper WARNING line reached DB")
check(all(e[2] == "tiktok" for e in es), "platform column = tiktok")
check(any("stub scraper warning" in l.get("message", "") for l in monthly_file_lines("tiktok", "tiktok")), "monthly file has the scraper warning")

# per-keyword generic exception -> PARTIAL
def scrape_some(**kw):
    if kw["keyword"] == "kw2": raise RuntimeError("one bad keyword")
    return 2
tmain.scrape_keyword = scrape_some
tmain.main(args())
r = new_runs("tiktok")[-1]
check(r["status"] == "PARTIAL" and r["errors"] >= 1, f"one failed keyword -> PARTIAL ({r['status']}, errors={r['errors']})")
check(any(e[0] == "ERROR" for e in entries(r["run_id"])), "ERROR line logged")

# systemic API errors -> aborted, FAILED
def scrape_ed(**kw): raise EDError(495, "daily limit")
tmain.scrape_keyword = scrape_ed
rc = tmain.main(args())
r = new_runs("tiktok")[-1]
check(rc == 1 and r["status"] == "FAILED", f"3 consecutive EDErrors -> FAILED, rc=1 ({r['status']})")

# crash: EDClient construction fails -> FAILED and exception propagates unchanged
def bad_client(token): raise ValueError("client exploded")
tmain.EDClient = bad_client
try:
    tmain.main(args()); raised = None
except ValueError as e:
    raised = e
check(raised is not None and str(raised) == "client exploded", "exception propagates unchanged")
r = new_runs("tiktok")[-1]
check(r["status"] == "FAILED", f"crash -> FAILED ({r['status']})")

# config failure (targets unreadable) -> FAILED run, rc 1
tmain.EDClient = EDClient
tmain.load_keywords = config_loader.load_keywords
target_store.load_target_rows = down
rc = tmain.main(args())
r = new_runs("tiktok")[-1]
check(rc == 1 and r["status"] == "FAILED", f"unreadable targets -> rc=1, FAILED ({r['status']})")
target_store.load_target_rows = orig

# no targets -> SKIPPED
tmain.load_keywords = lambda cfg: []
rc = tmain.main(args())
check(rc == 0 and new_runs("tiktok")[-1]["status"] == "SKIPPED", "no enabled keywords -> SKIPPED")

print("cleaned runs:", cleanup("tiktok"))
finish()
