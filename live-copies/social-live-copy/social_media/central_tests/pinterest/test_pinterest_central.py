"""python3 central_tests/pinterest/test_pinterest_central.py  (scratch DB 127.0.0.1:55432)"""
import importlib.util, json, shutil, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _groupa_common import *  # noqa

stub_modules("sqlalchemy", "playwright", "playwright.sync_api")
PIN = SM_ROOT / "pinterest"
legacy_logs = PIN / "logs"
had_logs = legacy_logs.exists()
sys.path.insert(0, str(PIN))
spec = importlib.util.spec_from_file_location("pin_scraper", PIN / "pinterest_daily_scraper_v2.py")
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)

# ---- (a) targets ----
ref = json.load(open(REF_ROOT / "pinterest" / "config" / "keywords.json", encoding="utf-8"))["keywords"]
exp = [k["keyword"].strip().lower() for k in ref if k.get("enabled", True) and k["keyword"].strip()]
got = m.load_keywords()
check(abs(len(got) - len(exp)) <= 1, f"pinterest enabled keywords {len(got)} ~= config {len(exp)} (config has 1 case-duplicate; scratch DB has 1 extra row)")
uniq = list(dict.fromkeys(exp))          # importer de-duplicates case-insensitively
extra = [k for k in got if k not in set(uniq)]
check(set(uniq) <= set(got) and [k for k in got if k in set(uniq)] == uniq,
      f"all {len(uniq)} unique config keywords present, lower-cased, same order (DB-only extras: {extra})")
check(m.KEYWORDS == [], "KEYWORDS no longer loaded at import time")
batch, start, nxt = None, None, None
m.STATE_FILE = Path(LOGS_ROOT) / "pin_state.txt"
batch, start, nxt = m.get_keyword_batch()
check(len(batch) == m.KEYWORDS_PER_RUN and batch == got[:m.KEYWORDS_PER_RUN] and nxt == m.KEYWORDS_PER_RUN % len(got),
      "get_keyword_batch rotation unchanged (state file keeps rotation)")
check(len(m.KEYWORDS) == len(got), "KEYWORDS refreshed per run")

# ---- (b) legacy logger mirrored centrally ----
L = m.PipelineRunLogger(pipeline_name="pinterest_keyword_scraper", item_type="PIN")
L.start()
L.set_items_loaded(8); L.set_items_processed(8)
L.set_rows_collected(30); L.increment_rows_inserted(20); L.increment_duplicates(10)
L.warning("stub-warning"); L.error("stub-error")
L.finish_partial_success("done with problems")
r = new_runs("pinterest")[-1]
check(r["status"] == "PARTIAL", f"status PARTIAL ({r['status']})")
check((r["targets_loaded"], r["targets_processed"], r["items_processed"], r["items_saved"], r["duplicates"]) == (8, 8, 30, 20, 10),
      f"counters {(r['targets_loaded'], r['targets_processed'], r['items_processed'], r['items_saved'], r['duplicates'])}")
es = entries(r["run_id"]); lv = {e[0] for e in es}
check({"INFO", "WARNING", "ERROR"} <= lv, f"levels in DB {sorted(lv)}")
check(all(e[2] == "pinterest" for e in es), "platform column = pinterest")
check(any(l.get("level") == "ERROR" for l in monthly_file_lines("pinterest", "pinterest")), "monthly file has ERROR line")

# success
L = m.PipelineRunLogger(pipeline_name="pinterest_keyword_scraper", item_type="PIN"); L.start()
L.set_items_loaded(2); L.finish_success("ok")
check(new_runs("pinterest")[-1]["status"] == "SUCCESS", "success run SUCCESS")
# failed
L = m.PipelineRunLogger(pipeline_name="pinterest_keyword_scraper", item_type="PIN"); L.start()
L.finish_failed("bad")
check(new_runs("pinterest")[-1]["status"] == "FAILED", "failed run FAILED")

# crash in main(): target loading fails -> run FAILED, exception propagates unchanged
def bad_load():
    raise RuntimeError("targets unavailable")
m.load_keywords = bad_load
try:
    m.main(); raised = None
except RuntimeError as e:
    raised = e
check(raised is not None and str(raised) == "targets unavailable", "exception from target loading propagates unchanged")
r = new_runs("pinterest")[-1]
check(r["status"] == "FAILED", f"crash run marked FAILED ({r['status']})")
check(any(e[0] == "ERROR" for e in entries(r["run_id"])), "ERROR line recorded for the crash")

print("cleaned runs:", cleanup("pinterest"))
if not had_logs:
    shutil.rmtree(legacy_logs, ignore_errors=True)
finish()
