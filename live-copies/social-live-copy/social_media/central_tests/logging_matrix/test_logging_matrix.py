"""Logging matrix: every platform key x {levels, traceback, uncaught exception, SIGTERM,
monthly file, DB retention}. Scratch DB only."""
import uuid, os, sys, subprocess, textwrap, logging, json, time
from datetime import datetime, timezone, timedelta
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _groupa_common import *   # noqa
from central_logging.scraper_run_logger import ScraperRunLogger, PLATFORM_DIRS
from central_logging.run_scope import central_run, report_run

con = db(); con.autocommit = True; cur = con.cursor()
def q(sql, *a):
    cur.execute(sql, a); return cur.fetchall()

def l_is_err(E):
    return any(l == 'ERROR' and 'block-friendly' in m for l, m in E)

def entries(run_id):
    return q("select level,message from platform_log_entries where run_id=%s order by logged_at,id", run_id)
def run_row(run_id):
    return q("select status,errors,error_summary from scraper_runs where run_id=%s", run_id)

month = datetime.now(timezone.utc).strftime("%Y-%m")
CHILD = textwrap.dedent('''
    import sys, logging, os, time
    sys.path.insert(0, {sm!r})
    from central_logging.scraper_run_logger import ScraperRunLogger
    r = ScraperRunLogger({plat!r}, "child", run_id={rid!r})
    log = logging.getLogger("child"); log.propagate = False; log.setLevel(logging.DEBUG)
    log.addHandler(logging.StreamHandler()); log.addHandler(r.logging_handler())
    log.info("child started")
    {body}
''')
env = dict(os.environ)

for plat in PLATFORM_DIRS:
    tag = f"[{plat}]"
    # --- 1. levels + traceback + monthly file (propagate=False logger, like several scrapers)
    r = ScraperRunLogger(plat, "matrix")
    lg = logging.getLogger(f"m.{plat}"); lg.propagate = False; lg.setLevel(logging.DEBUG)
    lg.addHandler(r.logging_handler())
    lg.debug("dbg-line"); lg.info("info-line"); lg.warning("warn-line"); lg.error("err-line"); lg.critical("crit-line")
    try:
        1 / 0
    except ZeroDivisionError:
        lg.exception("exc-line")
    r.finish_run(status="PARTIAL"); rid = r.run_id
    E = entries(rid)
    lv = {m: l for l, m in E}
    check(lv.get("info-line") == "INFO", f"{tag} INFO reaches DB")
    check(lv.get("warn-line") == "WARNING", f"{tag} WARNING reaches DB")
    check(lv.get("err-line") == "ERROR", f"{tag} ERROR reaches DB")
    check(lv.get("crit-line") == "ERROR", f"{tag} CRITICAL stored as ERROR (UI filter)")
    check("dbg-line" not in lv, f"{tag} DEBUG not stored in DB (min level INFO)")
    exc = [m for l, m in E if m.startswith("exc-line")]
    check(bool(exc) and "ZeroDivisionError" in exc[0] and "Traceback" in exc[0], f"{tag} logger.exception keeps traceback in DB")
    f = Path(LOGS_ROOT) / PLATFORM_DIRS[plat] / "logs" / f"{plat}_{month}.log"
    txt = f.read_text() if f.exists() else ""
    check("warn-line" in txt and "ZeroDivisionError" in txt and "err-line" in txt, f"{tag} monthly file appended (INFO/WARNING/ERROR + traceback)")
    n1 = txt.count("\n")
    r2 = ScraperRunLogger(plat, "matrix2"); r2.info("second-run"); r2.finish_run()
    check(f.read_text().count("\n") > n1 and "info-line" in f.read_text(), f"{tag} 2nd run appends to the same monthly file")
    check(run_row(rid)[0][0] == "PARTIAL", f"{tag} run row status")

    # --- 2. central_run raising
    @central_run(plat, "decorated")
    def boom():
        logging.getLogger().warning("before-boom")
        raise ValueError("kaboom")
    try: boom()
    except ValueError: pass
    last = q("select run_id,status from scraper_runs where platform=%s and scraper_name='decorated' order by started_at desc limit 1", plat)[0]
    E = entries(last[0])
    check(last[1] == "FAILED", f"{tag} central_run exception -> FAILED")
    check(any("Traceback" in m and "kaboom" in m for _, m in E), f"{tag} central_run exception traceback in DB")
    check(any(l == "ERROR" for l, _ in E), f"{tag} central_run exception logged at ERROR")


    # --- 2b. legacy ERROR_START/ERROR_END block => ONE entry; propagate=False logger captured by central_run
    own = logging.getLogger(f"own.{plat}"); own.propagate = False; own.setLevel(logging.INFO)   # module-level, pre-existing
    @central_run(plat, "blockcase")
    def blk():
        own.error("ERROR_START"); own.error("Friendly Message : block-friendly"); own.error("Exception Type : HTTPError")
        own.error("Traceback:"); own.error("Traceback (most recent call last):"); own.error("  File x, line 1")
        own.error("requests.exceptions.HTTPError: 502"); own.error("ERROR_END")
        own.info("own-logger-info")
    blk()
    rid2 = q("select run_id from scraper_runs where platform=%s and scraper_name='blockcase' order by started_at desc limit 1", plat)[0][0]
    E2 = entries(rid2)
    blocks = [m for l, m in E2 if "block-friendly" in m]
    check(len(blocks) == 1 and l_is_err(E2) and "Traceback (most recent call last)" in blocks[0] and "HTTPError: 502" in blocks[0],
          f"{tag} structured ERROR block stored as one ERROR entry with traceback")
    check(not any(m.strip() in ("ERROR_START", "ERROR_END") for _, m in E2), f"{tag} block markers not stored as separate rows")
    check(any(m == "own-logger-info" for _, m in E2), f"{tag} propagate=False logger reaches DB via central_run")

    # --- 3. uncaught exception in a child process
    rid = str(uuid.uuid4())
    code = CHILD.format(sm=str(SM_ROOT), plat=plat, rid=rid, body="raise RuntimeError('uncaught-boom')")
    subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, timeout=60)
    E = entries(rid)
    check(run_row(rid) and run_row(rid)[0][0] == "FAILED", f"{tag} uncaught exception -> run FAILED")
    check(any(l == "ERROR" and "uncaught-boom" in m and "Traceback" in m for l, m in E), f"{tag} uncaught exception traceback in DB")

    # --- 4. SIGTERM (launcher timeout kill)
    rid = str(uuid.uuid4())
    code = CHILD.format(sm=str(SM_ROOT), plat=plat, rid=rid, body="print('ready', flush=True); time.sleep(60)")
    p = subprocess.Popen([sys.executable, "-c", code], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    p.stdout.readline(); p.terminate(); p.wait(30)
    check(run_row(rid) and run_row(rid)[0][0] == "FAILED", f"{tag} SIGTERM -> run FAILED (not left RUNNING)")
    check(any(l == "ERROR" and "SIGTERM" in m for l, m in entries(rid)), f"{tag} SIGTERM logged at ERROR")

# --- 5. retention: 180 days (6 months)
cur.execute("select ensure_log_partition((date_trunc('month', now() - interval '300 days'))::date)")
old = datetime.now(timezone.utc) - timedelta(days=300)
mid = datetime.now(timezone.utc) - timedelta(days=100)
cur.execute("insert into scraper_runs(run_id,platform,scraper_name,started_at,status) values ('00000000-0000-0000-0000-0000000000a1','reddit','x',%s,'SUCCESS'),('00000000-0000-0000-0000-0000000000b2','reddit','x',%s,'SUCCESS')", (old, mid))
cur.execute("insert into platform_log_entries(logged_at,platform,scraper_name,run_id,level,message,logger_name) values (%s,'reddit','x','00000000-0000-0000-0000-0000000000a1','INFO','old','x')", (old,))
cur.execute("select ensure_log_partition((date_trunc('month', now() - interval '100 days'))::date)")
cur.execute("insert into platform_log_entries(logged_at,platform,scraper_name,run_id,level,message,logger_name) values (%s,'reddit','x','00000000-0000-0000-0000-0000000000b2','INFO','recent','x')", (mid,))
d = Path(LOGS_ROOT) / "reddit" / "logs"
oldm = (datetime.now(timezone.utc) - timedelta(days=300)).strftime("%Y-%m"); midm = mid.strftime("%Y-%m")
(d / f"reddit_{oldm}.log").write_text("old\n"); (d / f"reddit_{midm}.log").write_text("mid\n")
r = ScraperRunLogger("reddit", "retention"); r.finish_run()
check(not q("select 1 from platform_log_entries where run_id='00000000-0000-0000-0000-0000000000a1'"), "retention: DB log rows >180d removed")
check(bool(q("select 1 from platform_log_entries where run_id='00000000-0000-0000-0000-0000000000b2'")), "retention: DB log rows <180d kept")
check(not q("select 1 from scraper_runs where run_id='00000000-0000-0000-0000-0000000000a1'"), "retention: run rows >180d removed")
check(bool(q("select 1 from scraper_runs where run_id='00000000-0000-0000-0000-0000000000b2'")), "retention: run rows <180d kept")
check(not (d / f"reddit_{oldm}.log").exists(), "retention: monthly file older than 6 months deleted")
check((d / f"reddit_{midm}.log").exists(), "retention: recent monthly file kept")
finish()
