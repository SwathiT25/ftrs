"""python3 central_tests/reddit/test_reddit_central.py  (scratch DB 127.0.0.1:55432)"""
import importlib.util, json, logging, os, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _groupa_common import *  # noqa

spec = importlib.util.spec_from_file_location("reddit_data", SM_ROOT / "reddit" / "reddit_data.py")
rd = importlib.util.module_from_spec(spec); spec.loader.exec_module(rd)

# ---- (a) keywords from monitor_targets == config keyword_groups ----
cfg = json.load(open(REF_ROOT / "reddit" / "config.json", encoding="utf-8"))
exp, seen = [], set()
for g, ws in cfg["keyword_groups"].items():
    for w in ws:
        if w.strip() and w.strip().lower() not in seen:
            seen.add(w.strip().lower()); exp.append((g, w.strip()))
got = rd._keywords({})
# the scratch DB holds the reference config's 23 keywords plus other reddit groups imported
# from other configs, so the file's keywords must be a subset, in the same relative order.
gotd = {w.lower(): g for g, w in got}
check(len(got) == len({w.lower() for _, w in got}), "no duplicate keywords returned")
check(all(w.lower() in gotd and gotd[w.lower()] == g for g, w in exp),
      f"all {len(exp)} config.json keywords present with the same group name (DB total {len(got)})")
check(rd._keywords({"ensembledata": {"priority_keywords": [exp[-1][1]]}})[0][1] == exp[-1][1],
      "priority_keywords from config still moves keyword first")

# ---- (b) logging hook ----
os.environ["ENSEMBLEDATA_TOKEN"] = "fake"
rd._load_config = lambda: {"ensembledata": {"keyword_delay": 0}}
rd._keywords = lambda c: [("g", "kw1"), ("g", "kw2"), ("g", "kw3")]
rd.time.sleep = lambda s: None
class Cur:
    def __enter__(s): return s
    def __exit__(s, *a): return False
    def execute(s, *a, **k): pass
class Conn:
    def cursor(s): return Cur()
    def commit(s): pass
    def rollback(s): pass
    def close(s): pass
rd._db_connect = lambda: Conn()
rd._ensure_table = lambda c: None
rd._existing_ids = lambda c, ids: {ids[0]}
rd._insert = lambda c, rows: [r["id"] for r in rows]
import datetime as _dt
def mk(i):
    return {"id": f"p{i}", "_created": _dt.datetime.now(_dt.timezone.utc), "_score": i, **{f: "x" for f in rd.RSS_FIELDS if f != "id"}}
def fake_fetch(session, token, keyword, cfg, logger):
    logger.warning("stub warning for %s", keyword)
    return [{"n": 1}]
rd._fetch_keyword = fake_fetch
state = {"n": 0}
def fake_norm(item, kw):
    state["n"] += 1
    r = mk(state["n"]); r["id"] = "p%d" % state["n"]; return r
rd._normalize = fake_norm
out = Path(LOGS_ROOT) / "out"
lg = logging.getLogger("reddit_test"); lg.setLevel(logging.INFO)
rd.run(str(out), lg)
r = new_runs("reddit")[-1]
check(r["status"] == "SUCCESS", f"success run status={r['status']}")
check((r["targets_loaded"], r["items_processed"], r["items_saved"], r["duplicates"]) == (3, 3, 2, 1),
      f"counters loaded/seen/saved/dups = {(r['targets_loaded'], r['items_processed'], r['items_saved'], r['duplicates'])}")
lv = [e[0] for e in entries(r["run_id"])]
check("WARNING" in lv and "INFO" in lv, "WARNING and INFO lines reached platform_log_entries")
check(all(e[2] == "reddit" for e in entries(r["run_id"])), "platform column = reddit")
check(any(l.get("level") == "WARNING" for l in monthly_file_lines("reddit", "reddit")), "monthly file has the WARNING line")

# limit hit -> PARTIAL
def limit_fetch(session, token, keyword, cfg, logger):
    if keyword == "kw2":
        raise rd.DailyLimitReached()
    return [{"n": 1}]
rd._fetch_keyword = limit_fetch
rd.run(str(out), lg)
r = new_runs("reddit")[-1]
check(r["status"] == "PARTIAL" and r["errors"] == 1, f"limit-hit run PARTIAL with 1 error ({r['status']},{r['errors']})")

# no candidates + limit hit -> FAILED
def limit_all(*a, **k): raise rd.DailyLimitReached()
rd._fetch_keyword = limit_all
rd.run(str(out), lg)
r = new_runs("reddit")[-1]
check(r["status"] == "FAILED", f"limit with nothing stored -> FAILED ({r['status']})")

# crash -> FAILED, exception propagates unchanged
def boom(*a, **k): raise ValueError("kaboom")
rd._fetch_keyword = boom
try:
    rd.run(str(out), lg); raised = None
except ValueError as e:
    raised = e
check(raised is not None and str(raised) == "kaboom", "exception propagated unchanged")
r = new_runs("reddit")[-1]
check(r["status"] == "FAILED" and "kaboom" in (r["message"] or ""), f"crash run FAILED ({r['status']}, {r['message']})")
check(any(e[0] == "ERROR" for e in entries(r["run_id"])), "ERROR line logged for crash")
print("cleaned runs:", cleanup("reddit"))
finish()
