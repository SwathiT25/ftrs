"""Shared helpers for the Group B central tests (facebook/instagram/linkedin/whatsapp).
Plain python, no pytest.  Scratch DB: 127.0.0.1:55432 scratch_social."""
import ast, glob, importlib.util, json, os, sys, tempfile

SM = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # .../social_media
REF = "/home/pazil/Social_media2.0"
for k, v in dict(DB_HOST="127.0.0.1", DB_PORT="55432", DB_NAME="scratch_social",
                 DB_USER="scratch", DB_PASSWORD="scratchpw").items():
    os.environ[k] = v
os.environ.setdefault("CENTRAL_LOG_DB_MIN_LEVEL", "INFO")
TMP_ROOT = tempfile.mkdtemp(prefix="central_b_logs_")
os.environ["SOCIAL_MEDIA_ROOT"] = TMP_ROOT
if SM not in sys.path:
    sys.path.insert(0, SM)

import types
import psycopg2

# sqlalchemy is not installed here; the legacy LinkedIn logger imports it only for its own
# (legacy) run table.  Stub it: every legacy DB write fails (and is swallowed, as in production
# with the DB down) while the central bridge writes through psycopg2.
if "sqlalchemy" not in sys.modules:
    try:
        import sqlalchemy  # noqa
    except ImportError:
        _sa = types.ModuleType("sqlalchemy")
        class _Eng:
            def begin(self): raise RuntimeError("sqlalchemy stub")
            connect = begin
        _sa.create_engine = lambda *a, **k: _Eng()
        _sa.text = lambda s, *a, **k: s
        sys.modules["sqlalchemy"] = _sa


def is_subsequence(small, big):
    it = iter(big)
    return all(any(x == y for y in it) for x in small)

FAILS = []


def check(cond, label):
    print(("PASS " if cond else "FAIL ") + label)
    if not cond:
        FAILS.append(label)


def finish():
    print("ALL PASSED" if not FAILS else f"{len(FAILS)} FAILED: {FAILS}")
    sys.exit(1 if FAILS else 0)


def db():
    return psycopg2.connect(host="127.0.0.1", port=55432, dbname="scratch_social",
                            user="scratch", password="scratchpw")


def ref_json(rel):
    with open(os.path.join(REF, rel), encoding="utf-8-sig") as f:
        return json.load(f)


def extract_funcs(path, names, ns):
    """exec only the named top-level functions of a script (the scripts run on import)."""
    tree = ast.parse(open(path, encoding="utf-8").read())
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names:
            m = ast.Module(body=[node], type_ignores=[])
            node.decorator_list = [d for d in node.decorator_list] if ns.get("_keep_decorators") else []
            exec(compile(ast.fix_missing_locations(m), path, "exec"), ns)
    missing = [n for n in names if n not in ns]
    assert not missing, f"functions not found: {missing}"
    return ns


def load_module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_row(run_id):
    c = db(); cur = c.cursor()
    cur.execute("""select platform,status,targets_loaded,targets_processed,items_processed,items_saved,
                   duplicates,errors from scraper_runs where run_id=%s""", (run_id,))
    r = cur.fetchone(); c.close(); return r


def entries(run_id):
    c = db(); cur = c.cursor()
    cur.execute("select platform,level,message from platform_log_entries where run_id=%s order by logged_at", (run_id,))
    r = cur.fetchall(); c.close(); return r


def month_file_lines(platform_dir, platform):
    out = []
    for fn in glob.glob(os.path.join(TMP_ROOT, platform_dir, "logs", f"{platform}_*.log")):
        out += [json.loads(l) for l in open(fn, encoding="utf-8") if l.strip()]
    return out


def cleanup(run_ids):
    c = db(); cur = c.cursor()
    for t in ("platform_log_entries", "scraper_run_targets", "scraper_runs"):
        cur.execute(f"delete from {t} where run_id = any(%s::uuid[])", (list(run_ids),))
    c.commit(); c.close()


def drive_legacy(cls, pipeline_name, item_type, platform, platform_dir, error_call, stdlib_logger=None):
    """success / warning+error (partial) / failed scenarios on a legacy *PipelineRunLogger class."""
    ids = []
    # 1) success with a warning
    L = cls(pipeline_name, item_type); ids.append(L.run_id)
    L.start(); L.set_items_loaded(3)
    for _ in range(3): L.increment_items_processed()
    L.set_rows_collected(10); L.increment_rows_inserted(4); L.increment_duplicates(6)
    L.warning("test warning W1")
    import logging
    (logging.getLogger(stdlib_logger) if stdlib_logger else L.logger).warning("STDLIB-WARN-S1")
    L.finish_success("ok")
    r = run_row(L.run_id)
    check(r is not None and r[0] == platform and r[1] == "SUCCESS", f"{platform}: success row {r}")
    check(r is not None and r[2:7] == (3, 3, 10, 4, 6), f"{platform}: counters loaded/processed/found/saved/dups {r and r[2:7]}")
    e = entries(L.run_id)
    check(any(x[1] == "WARNING" and "W1" in x[2] and x[0] == platform for x in e), f"{platform}: WARNING line in platform_log_entries")
    check(any("STDLIB-WARN-S1" in x[2] and x[1] == "WARNING" for x in e), f"{platform}: stdlib logger WARNING reaches central log")
    # 2) error + partial
    L = cls(pipeline_name, item_type); ids.append(L.run_id)
    L.start(); L.set_items_loaded(2); L.increment_items_processed(2)
    error_call(L)
    L.finish_partial_success("partial")
    r = run_row(L.run_id)
    check(r is not None and r[1] == "PARTIAL" and r[7] >= 1, f"{platform}: partial row with error count {r}")
    check(any(x[1] == "ERROR" and "boom" in x[2] for x in entries(L.run_id)), f"{platform}: ERROR line in platform_log_entries")
    # 3) failed
    L = cls(pipeline_name, item_type); ids.append(L.run_id)
    L.start(); L.set_items_loaded(1)
    L.finish_failed("crashed")
    r = run_row(L.run_id)
    check(r is not None and r[1] == "FAILED", f"{platform}: failed row {r}")
    # monthly file
    lines = month_file_lines(platform_dir, platform)
    check(len(lines) > 0 and any("W1" in str(l.get("message")) for l in lines), f"{platform}: monthly file under temp root has lines ({len(lines)})")
    check(all(l.get("level") for l in lines), f"{platform}: file lines are JSON with level")
    return ids
