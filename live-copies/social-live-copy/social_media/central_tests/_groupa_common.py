"""Shared helpers for the central-logging / monitor_targets tests (scratch DB only)."""
import json, os, sys, tempfile, types
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

SM_ROOT = Path(__file__).resolve().parents[1]          # social_media/
REF_ROOT = Path("/home/pazil/Social_media2.0")          # read-only live scrapers + configs
for k, v in dict(DB_HOST="127.0.0.1", DB_PORT="55432", DB_NAME="scratch_social",
                 DB_USER="scratch", DB_PASSWORD="scratchpw").items():
    os.environ[k] = v
LOGS_ROOT = tempfile.mkdtemp(prefix="central_test_logs_")
os.environ["SOCIAL_MEDIA_ROOT"] = LOGS_ROOT
if str(SM_ROOT) not in sys.path:
    sys.path.append(str(SM_ROOT))

import psycopg2  # noqa: E402

T0 = datetime.now(timezone.utc)
FAILS = []


def check(cond, label):
    print(("PASS  " if cond else "FAIL  ") + label)
    if not cond:
        FAILS.append(label)


def finish():
    print("\nRESULT:", "ALL PASSED" if not FAILS else f"{len(FAILS)} FAILED: {FAILS}")
    sys.exit(1 if FAILS else 0)


def db():
    return psycopg2.connect(host="127.0.0.1", port=55432, dbname="scratch_social",
                            user="scratch", password="scratchpw")


class _StubMod(types.ModuleType):
    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return mock.MagicMock(name=f"{self.__name__}.{name}")


def stub_modules(*names):
    """Install permissive stubs for third-party packages that are not installed here
    (sqlalchemy, playwright, ensembledata ...). Existing real modules are left alone."""
    import importlib.util
    for n in names:
        if n in sys.modules:
            continue
        top = n.split(".")[0]
        try:
            if importlib.util.find_spec(top) is not None and "." not in n:
                continue
        except Exception:
            pass
        m = _StubMod(n)
        if n == "sqlalchemy":
            m.text = lambda s: s
        sys.modules[n] = m


def stub_sqlalchemy():
    stub_modules("sqlalchemy")


def new_runs(platform):
    """scraper_runs rows of `platform` started during this test process, oldest first."""
    with db() as c, c.cursor() as cur:
        cur.execute("""SELECT run_id,status,targets_loaded,targets_processed,items_processed,items_saved,
                       duplicates,errors,status_message,scraper_name,target_type,log_file FROM scraper_runs
                       WHERE platform=%s AND started_at>=%s ORDER BY started_at""", (platform, T0))
        cols = ("run_id status targets_loaded targets_processed items_processed items_saved duplicates "
                "errors message scraper_name target_type log_file").split()
        return [dict(zip(cols, r)) for r in cur.fetchall()]


def entries(run_id):
    with db() as c, c.cursor() as cur:
        cur.execute("SELECT level,message,platform FROM platform_log_entries WHERE run_id=%s ORDER BY logged_at",
                    (run_id,))
        return cur.fetchall()


def monthly_file_lines(platform_dir, platform):
    p = Path(LOGS_ROOT) / platform_dir / "logs" / f"{platform}_{datetime.now(timezone.utc):%Y-%m}.log"
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []


def cleanup(platform):
    """Delete the rows THIS test created (by run_id)."""
    ids = [r["run_id"] for r in new_runs(platform)]
    with db() as c, c.cursor() as cur:
        for t in ("platform_log_entries", "scraper_run_targets", "scraper_runs"):
            cur.execute(f"DELETE FROM {t} WHERE run_id::text = ANY(%s)", (ids,))
        c.commit()
    return len(ids)
