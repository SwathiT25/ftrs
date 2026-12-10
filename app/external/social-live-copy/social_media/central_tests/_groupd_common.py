"""Shared helpers for the Group D central tests (plain python, no pytest)."""
import os, sys, tempfile, json, shutil, atexit
from pathlib import Path

SM_ROOT = Path(__file__).resolve().parents[1]
REF_ROOT = Path("/home/pazil/Social_media2.0")

# scratch DB + temp logs root; must be set BEFORE importing any scraper module
for k, v in dict(DB_HOST="127.0.0.1", DB_PORT="55432", DB_NAME="scratch_social",
                 DB_USER="scratch", DB_PASSWORD="scratchpw").items():
    os.environ[k] = v
LOGS_ROOT = tempfile.mkdtemp(prefix="central_groupd_")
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


# ---- extras for Group D -----------------------------------------------------------------------
import ast as _ast, types as _types
from datetime import datetime, timezone, timedelta

if "sqlalchemy" not in sys.modules:       # not installed here; legacy run tables are not under test
    try:
        import sqlalchemy  # noqa: F401
    except ImportError:
        _sa = _types.ModuleType("sqlalchemy")

        class _Eng:
            def begin(self): raise RuntimeError("sqlalchemy stub")
            connect = begin
        _sa.create_engine = lambda *a, **k: _Eng()
        _sa.text = lambda s, *a, **k: s
        sys.modules["sqlalchemy"] = _sa


def now_minus(sec=5):
    return datetime.now(timezone.utc) - timedelta(seconds=sec)


def extract_funcs(path, names, ns):
    """exec only the named top-level functions of a script (decorators dropped)."""
    tree = _ast.parse(Path(path).read_text(encoding="utf-8-sig"))
    for node in tree.body:
        if isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef)) and node.name in names:
            node.decorator_list = []
            exec(compile(_ast.fix_missing_locations(_ast.Module(body=[node], type_ignores=[])), str(path), "exec"), ns)
    missing = [n for n in names if n not in ns]
    assert not missing, f"functions not found: {missing}"
    return ns


def run_row(conn, run_id):
    cur = conn.cursor()
    cur.execute("""SELECT status,targets_loaded,targets_processed,items_processed,items_saved,duplicates,errors,
                          platform,scraper_name FROM scraper_runs WHERE run_id::text=%s""", (str(run_id),))
    return cur.fetchone()


def newest_run(conn, platform, since):
    rows = runs_for(conn, platform, since)
    return rows[-1] if rows else None


def monthly_lines(platform_dir, platform):
    txt = monthly_file_text(platform_dir, platform)
    out = []
    for ln in txt.splitlines():
        try:
            out.append(json.loads(ln))
        except Exception:
            pass
    return out


def source_has(path, needle):
    return needle in Path(path).read_text(encoding="utf-8")


def load_class(path, clsname, modname="_legacy_logger_mod"):
    """Import a legacy *PipelineRunLogger module by path and return the class."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(modname, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[modname] = mod
    spec.loader.exec_module(mod)
    return getattr(mod, clsname)


def drive_real_legacy(L, platform, platform_dir, calls, label, owns_row):
    """Drive a real legacy logger class (its own DB writes are stubbed out / swallowed) and assert what the
    central bridge produced. `calls` = dict of callables: start, ok, warn, err, exc, finish_ok, finish_fail."""
    conn = db()
    t0 = now_minus(5)
    ids = []
    check(f"{label}: class is wrapped by central_bridge for '{platform}'",
          getattr(L, "_central_bridge_platform", None) == platform, str(getattr(L, "_central_bridge_platform", None)))
    # run 1: success path with warning + info
    a = L(); calls["start"](a); calls["warn"](a); calls["ok"](a); calls["finish_ok"](a)
    ca = a.__dict__.get("_central")
    check(f"{label}: central run opened by start()", ca is not None)
    if ca:
        ids.append(ca.run_id)
        r = run_row(conn, ca.run_id)
        check(f"{label}: scraper_runs row exists for platform {platform}", r is not None and r[7] == platform, str(r))
        if not owns_row and r:
            check(f"{label}: counters mirrored + final status SUCCESS", r[0] == "SUCCESS" and r[1] == calls["loaded"]
                  and r[4] == calls["saved"], str(r))
        ents = entries_for(conn, ca.run_id)
        check(f"{label}: WARNING line reached platform_log_entries",
              any(l == "WARNING" and calls["warn_text"] in m for l, m in ents), str(ents[:5]))
        check(f"{label}: 'Pipeline run finished' logged", any("Pipeline run finished" in m for _l, m in ents))
    # run 2: error then partial finish
    b = L(); calls["start"](b); calls["err"](b); calls["exc"](b); calls["finish_fail"](b)
    cb = b.__dict__.get("_central")
    if cb:
        ids.append(cb.run_id)
        ents = entries_for(conn, cb.run_id)
        check(f"{label}: ERROR line reached platform_log_entries", any(l == "ERROR" for l, _m in ents), str(ents[:5]))
        r = run_row(conn, cb.run_id)
        if not owns_row and r:
            check(f"{label}: failed finish -> FAILED, errors counted", r[0] == "FAILED" and r[6] >= 1, str(r))
    # run 3: process dies without finish -> exit hook (simulated) marks it FAILED (non-owning loggers)
    c = L(); calls["start"](c)
    import atexit
    atexit._run_exitfuncs()
    cc = c.__dict__.get("_central")
    if cc:
        ids.append(cc.run_id)
        r = run_row(conn, cc.run_id)
        if not owns_row:
            check(f"{label}: unfinished run marked FAILED by the exit hook", r and r[0] == "FAILED", str(r))
        else:
            print(f"NOTE {label}: owns_run_row=True -> central never edits the legacy row (status stays {r and r[0]})")
    txt = monthly_file_text(platform_dir, platform)
    check(f"{label}: monthly file written under the temp logs root ({platform_dir}/logs/{platform}_YYYY-MM.log)",
          len(txt.strip().splitlines()) >= 3)
    check(f"{label}: monthly file contains the warning", calls["warn_text"] in txt)
    cur = conn.cursor()
    cur.execute("SELECT DISTINCT platform FROM platform_log_entries WHERE run_id::text = ANY(%s)", ([str(i) for i in ids],))
    check(f"{label}: platform_log_entries.platform == '{platform}'", [r[0] for r in cur.fetchall()] == [platform])
    cleanup(conn, [str(i) for i in ids])
    conn.close()
