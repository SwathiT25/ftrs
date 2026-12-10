"""Run after applying the migration:  python -m central_logging.selftest
Uses the same env vars as the scrapers. Writes platform='selftest' rows, then removes them."""
import json, os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from central_logging.scraper_run_logger import ScraperRunLogger

root = tempfile.mkdtemp(prefix="selftest_logs_")
with ScraperRunLogger("selftest", "selftest_scraper", logs_root=root) as L:
    L.set_targets_loaded(2)
    L.target_started("ok"); L.info("hello"); L.target_finished("ok", items_found=10, items_saved=7, duplicates=3)
    L.target_started("bad"); L.target_finished("bad", status="FAILED", error="boom")
rid = L.run_id
conn = L._connect()
cur = conn.cursor()
cur.execute("select status,targets_loaded,targets_processed,items_processed,items_saved,duplicates,errors from scraper_runs where run_id=%s", (rid,))
row = cur.fetchone(); print("scraper_runs :", row)
assert row == ("PARTIAL", 2, 2, 10, 7, 3, 1), "run row wrong"
cur.execute("select count(*) from platform_log_entries where run_id=%s", (rid,)); n_db = cur.fetchone()[0]
files = [f for f in os.listdir(os.path.join(root, "selftest", "logs"))]
n_file = sum(1 for _ in open(os.path.join(root, "selftest", "logs", files[0]), encoding="utf-8"))
print("log entries  : db=%d file=%d (%s)" % (n_db, n_file, files[0])); assert n_db == n_file > 0
for l in open(os.path.join(root, "selftest", "logs", files[0]), encoding="utf-8"): json.loads(l)
cur.execute("delete from platform_log_entries where run_id=%s", (rid,))
cur.execute("delete from scraper_run_targets where run_id=%s", (rid,))
cur.execute("delete from scraper_runs where run_id=%s", (rid,))
cur.execute("delete from platform_log_files where platform='selftest'")
cur.close()
conn.close()
print("SELFTEST PASSED")
