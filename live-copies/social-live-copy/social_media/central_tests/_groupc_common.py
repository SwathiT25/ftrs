"""Shared helpers for the Group C central tests (plain python, no pytest)."""
import os, sys, tempfile, json, shutil, atexit
from pathlib import Path

SM_ROOT = Path(__file__).resolve().parents[1]
REF_ROOT = Path("/home/pazil/Social_media2.0")

# scratch DB + temp logs root; must be set BEFORE importing any scraper module
for k, v in dict(DB_HOST="127.0.0.1", DB_PORT="55432", DB_NAME="scratch_social",
                 DB_USER="scratch", DB_PASSWORD="scratchpw").items():
    os.environ[k] = v
LOGS_ROOT = tempfile.mkdtemp(prefix="central_groupc_")
os.environ["SOCIAL_MEDIA_ROOT"] = LOGS_ROOT
if str(SM_ROOT) not in sys.path:
    sys.path.append(str(SM_ROOT))

import psycopg2

_FAILS = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f" -- {detail}" if (detail and not cond) else ""))
    if not cond:
        _FAILS.append(name)


def finish():
    shutil.rmtree(LOGS_ROOT, ignore_errors=True)
    print("RESULT:", "ALL PASSED" if not _FAILS else f"{len(_FAILS)} FAILED: {_FAILS}")
    sys.exit(1 if _FAILS else 0)


def ref_json(rel):
    with open(REF_ROOT / rel, encoding="utf-8-sig") as fh:
        return json.load(fh)


def db():
    c = psycopg2.connect(host="127.0.0.1", port=55432, dbname="scratch_social",
                         user="scratch", password="scratchpw")
    c.autocommit = True
    return c


def runs_for(conn, platform, since):
    cur = conn.cursor()
    cur.execute("""SELECT run_id,status,targets_loaded,targets_processed,items_processed,items_saved,
                          duplicates,errors,scraper_name FROM scraper_runs
                   WHERE platform=%s AND started_at>=%s ORDER BY started_at""", (platform, since))
    return cur.fetchall()


def entries_for(conn, run_id):
    cur = conn.cursor()
    cur.execute("SELECT level,message FROM platform_log_entries WHERE run_id::text=%s ORDER BY id", (str(run_id),))
    return cur.fetchall()


def cleanup(conn, run_ids):
    cur = conn.cursor()
    for t in ("scraper_run_targets", "platform_log_entries", "scraper_runs"):
        cur.execute(f"DELETE FROM {t} WHERE run_id::text = ANY(%s)", (list(run_ids),))


def monthly_file_text(platform_dir, platform):
    from datetime import datetime, timezone
    p = Path(LOGS_ROOT) / platform_dir / "logs" / f"{platform}_{datetime.now(timezone.utc):%Y-%m}.log"
    return p.read_text(encoding="utf-8") if p.exists() else ""


def stub_modules(*names):
    """Install MagicMock stand-ins for third-party packages that are not installed here."""
    from unittest.mock import MagicMock
    for n in names:
        try:
            __import__(n)
        except Exception:
            sys.modules[n] = MagicMock()
            for part in n.split("."):
                pass


def casefold_set(values):
    return {str(v).casefold() for v in values}


def drive_legacy_logger(L, platform, platform_dir, fns, since_label=""):
    """Run the 3 standard scenarios against a legacy *PipelineRunLogger class.
    fns: dict with callables taking the logger: ok(l), warn_err(l), crash_before_finish(l)
    Returns nothing; asserts via check()."""
    from datetime import datetime, timezone, timedelta
    t0 = datetime.now(timezone.utc) - timedelta(seconds=5)
    conn = db()
    ids = []
    # 1) success with a warning
    a = L(); fns["start"](a); fns["ok"](a)
    # 2) partial: error + exception
    b = L(); fns["start"](b); fns["partial"](b)
    # 3) crash: never finished -> atexit hook marks FAILED (simulated by calling the exit hook)
    c = L(); fns["start"](c); fns["crash"](c)
    import atexit
    atexit._run_exitfuncs()           # triggers central _on_exit for unfinished runs
    rows = {str(r[0]): r for r in runs_for(conn, platform, t0)}
    ra = rows.get(str(a.__dict__["_central"].run_id)) if "_central" in a.__dict__ else None
    check(f"{platform}: central run row created for success run", ra is not None)
    if ra:
        ids.append(str(ra[0]))
        check(f"{platform}: success status SUCCESS", ra[1] == "SUCCESS", ra[1])
        check(f"{platform}: counters mapped (targets_loaded={ra[2]}, saved={ra[5]})",
              ra[2] == fns["expect_loaded"] and ra[5] == fns["expect_saved"], str(ra))
        ents = entries_for(conn, ra[0])
        check(f"{platform}: WARNING line reached platform_log_entries",
              any(l == "WARNING" and fns["warn_text"] in m for l, m in ents), str(ents[:6]))
    rb = rows.get(str(b.__dict__["_central"].run_id)) if "_central" in b.__dict__ else None
    check(f"{platform}: partial run row created", rb is not None)
    if rb:
        ids.append(str(rb[0]))
        check(f"{platform}: partial status PARTIAL", rb[1] == "PARTIAL", rb[1])
        check(f"{platform}: errors counted", rb[7] >= 1, str(rb))
        ents = entries_for(conn, rb[0])
        check(f"{platform}: ERROR line reached platform_log_entries",
              any(l == "ERROR" for l, m in ents), str(ents[:6]))
    rc = rows.get(str(c.__dict__["_central"].run_id)) if "_central" in c.__dict__ else None
    check(f"{platform}: crash run row created", rc is not None)
    if rc:
        ids.append(str(rc[0]))
        check(f"{platform}: unfinished/crashed run marked FAILED", rc[1] == "FAILED", rc[1])
    txt = monthly_file_text(platform_dir, platform)
    check(f"{platform}: monthly file written under temp logs root", len(txt.strip().splitlines()) >= 3)
    check(f"{platform}: monthly file contains the warning", fns["warn_text"] in txt)
    cleanup(conn, ids)
    conn.close()
