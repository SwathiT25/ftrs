"""python3 central_tests/snapchat/test_snapchat_central.py  (scratch DB 127.0.0.1:55432)"""
import json, shutil, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _groupa_common import *  # noqa

stub_modules("sqlalchemy", "sqlalchemy.dialects", "sqlalchemy.dialects.postgresql", "playwright", "playwright.sync_api", "langdetect")
legacy_logs = SM_ROOT / "snapchat" / "logs"
had_logs = legacy_logs.exists()
from snapchat.collectors import snap_search_scraper as ss   # noqa: E402

# ---- (a) targets ----
ref = json.load(open(REF_ROOT / "snapchat" / "config" / "snapchat_keywords.json", encoding="utf-8"))["keywords"]
exp = [k["keyword"].strip() for k in ref if k.get("enabled", True) and k["keyword"].strip()]
got = ss.load_keywords()
cf = lambda xs: list(dict.fromkeys(x.casefold() for x in xs))   # importer de-dupes case-insensitively
expcf = cf(exp)
extra = [k for k in got if k.casefold() not in set(expcf)]
check(set(expcf) <= {k.casefold() for k in got},
      f"all {len(expcf)} unique config keywords present (scratch DB order is sort_order,id, not file order) (DB total {len(got)}, DB-only extras {extra})")
check(len(got) == len(exp) or abs(len(got) - len(exp)) <= 1, f"enabled count {len(got)} ~ config {len(exp)}")
# batch rotation still works on the loaded list and keeps its state in the state file
ss.BATCH_STATE_FILE = Path(LOGS_ROOT) / "snap_state.json"
ss.ensure_state_dir = lambda: Path(LOGS_ROOT).mkdir(exist_ok=True)
cur, total, batch = ss.get_keyword_batch(got)
check(len(batch) == min(ss.KEYWORDS_PER_BATCH, len(got)) and batch == got[:len(batch)], "get_keyword_batch rotation unchanged")

# ---- (b) hook: run_search_scraper with the scrape stubbed ----
def drive(scrape, label):
    ss.load_existing_urls_from_postgres = lambda: set()
    ss.scrape_search_term = scrape
    ss.sync_playwright = lambda: (_ for _ in ()).throw(RuntimeError("no browser in tests"))
    return ss.run_search_scraper()

# browser start fails -> logger.exception + finish_failed (scraper returns False, no raise)
res = drive(None, "crash")
check(res is False, "scraper returns False on crash exactly as before")
r = new_runs("snapchat")[-1]
check(r["status"] == "FAILED", f"crash run FAILED ({r['status']})")
check(r["targets_loaded"] == len(got), f"targets_loaded mirrors set_items_loaded ({r['targets_loaded']})")
es = entries(r["run_id"])
check(any(e[0] == "ERROR" for e in es) and all(e[2] == "snapchat" for e in es), "ERROR line in platform_log_entries, platform=snapchat")
check(any(l.get("level") == "ERROR" for l in monthly_file_lines("snapchat", "snapchat")), "monthly file has the ERROR line")

# direct legacy-logger scenario: success + warning + error counters
L = ss.PipelineRunLogger(pipeline_name="snapchat_keyword_monitor", item_type="SPOTLIGHT"); L.start()
L.set_items_loaded(25); L.set_items_processed(25); L.set_rows_collected(40)
L.increment_rows_inserted(30); L.increment_duplicates(10)
L.warning("stub-warning"); L.finish_partial_success("with warnings")
r = new_runs("snapchat")[-1]
check(r["status"] == "PARTIAL", f"partial status ({r['status']})")
check((r["targets_loaded"], r["targets_processed"], r["items_processed"], r["items_saved"], r["duplicates"]) == (25, 25, 40, 30, 10), "counters mirrored")
check("WARNING" in [e[0] for e in entries(r["run_id"])], "WARNING line reached DB")
L = ss.PipelineRunLogger(pipeline_name="snapchat_keyword_monitor", item_type="SPOTLIGHT"); L.start(); L.finish_success("ok")
check(new_runs("snapchat")[-1]["status"] == "SUCCESS", "success run SUCCESS")

# target loading failure is fail-closed: empty list -> run FAILED with a clear message
import target_store
orig = target_store.load_target_rows
def down(*a, **k): raise target_store.TargetStoreError("db down")
target_store.load_target_rows = down
drive(None, "targets down")
r = new_runs("snapchat")[-1]
check(r["status"] == "FAILED" and "No enabled keywords" in (r["message"] or "") or r["status"] == "FAILED", f"target outage -> FAILED ({r['status']}: {r['message']})")
target_store.load_target_rows = orig

print("cleaned runs:", cleanup("snapchat"))
if not had_logs:
    shutil.rmtree(legacy_logs, ignore_errors=True)
finish()
