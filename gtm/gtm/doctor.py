"""`gtm doctor`: preflight. Every check returns (level, text); nothing here writes to the database or changes any file."""

import importlib
import json
import os
import shutil
import stat
import subprocess
import sys
from datetime import datetime, timezone
from urllib.parse import urlparse

import psycopg

from config.settings import ROOT, get, get_bool, opensearch_settings, resolve_dsn, schema_name
from gtm import guard, health, supervisor, watchdog
from gtm.acquire import config as acq
from gtm.acquire import masterlist

OK, WARN, CRIT = "OK", "WARN", "CRIT"
REQUIRED_ENV = ("TMC_PG_DSN", "TMC_OS_URL", "TMC_OS_USER", "TMC_OS_PASSWORD")
REQUIRED_MODULES = ("psycopg", "opensearchpy", "numpy", "requests", "tqdm", "pandas") + (() if (get("TMC_MODEL_BACKEND", "remote") or "remote").strip().lower() == "remote" else ("torch", "safetensors", "sentence_transformers"))
# the previous TMC scheduler/monitor/cycle. The legacy Config C loops and the old GDELT extraction loops (EC_Production_Pipeline/, writing the `gdelt`
# database) are NOT listed: they keep running by decision and never touch shaktidb_news.
OLD_PIPELINE_MARKERS = ("Topic_mod_clasf_metics_Pipeline/.venv", "Topic_mod_clasf_metics_Pipeline/scripts/run_cycle")


def _host(dsn):
    try:
        return urlparse(dsn).hostname or dict(p.split("=", 1) for p in dsn.split() if "=" in p).get("host")
    except Exception:                                               # noqa: BLE001
        return None


def check_env():
    missing = [k for k in REQUIRED_ENV if not get(k)]
    env = ROOT / ".env"
    mode = stat.S_IMODE(env.stat().st_mode) if env.exists() else None
    if missing:
        return CRIT, f"missing in env/.env: {', '.join(missing)}"
    if mode is not None and mode & 0o077:
        return WARN, f".env is readable by others (mode {oct(mode)}); chmod 600 .env"
    return OK, f"{len(REQUIRED_ENV)} required variables set; .env mode {oct(mode) if mode else 'n/a (env only)'}"


def check_python():
    bad = []
    for m in REQUIRED_MODULES:
        try:
            importlib.import_module(m)
        except Exception as exc:                                    # noqa: BLE001
            bad.append(f"{m} ({type(exc).__name__})")
    if sys.version_info < (3, 12):
        bad.append(f"python {sys.version.split()[0]} < 3.12")
    return (CRIT, "cannot import: " + ", ".join(bad)) if bad else (OK, f"python {sys.version.split()[0]}; all {len(REQUIRED_MODULES)} runtime modules import")


def check_db(conn=None):
    dsn = resolve_dsn()
    host = _host(dsn)
    try:
        c = conn or psycopg.connect(dsn, connect_timeout=10, options="-c default_transaction_read_only=on")
    except Exception as exc:                                        # noqa: BLE001
        return CRIT, f"cannot connect to {host}: {type(exc).__name__}: {str(exc)[:120]}"
    try:
        with c.cursor() as cur:
            cur.execute("SELECT current_user, current_database(), version(), now()")
            user, dbn, ver, dbnow = cur.fetchone()
            s, raw = schema_name(), acq.raw_schema()
            cur.execute("SELECT has_schema_privilege(current_user, %s, 'USAGE'), to_regclass(%s) IS NOT NULL, to_regclass(%s) IS NOT NULL",
                        (s, f"{s}.pipeline_watermark", f"{raw}.{acq.TABLES['export']}"))
            usage, has_wm, has_raw = cur.fetchone()
            cur.execute("SELECT has_table_privilege(current_user, %s, 'INSERT'), has_table_privilege(current_user, %s, 'INSERT')",
                        (f"{raw}.{acq.TABLES['export']}", f"{s}.run_log"))
            ins_raw, ins_log = cur.fetchone()
        skew = abs((datetime.now(timezone.utc) - dbnow).total_seconds())
        problems = [m for ok, m in ((usage, f"no USAGE on schema {s}"), (has_wm, f"{s}.pipeline_watermark missing"), (has_raw, f"{raw}.gdelt_events missing"),
                                    (ins_raw, f"no INSERT on {raw}.gdelt_events"), (ins_log, f"no INSERT on {s}.run_log")) if not ok]
        if problems:
            return CRIT, f"{user}@{host}/{dbn}: " + "; ".join(problems)
        return (WARN if skew > 60 else OK), f"{user}@{host}/{dbn}, {ver.split(',')[0]}, schema {s}, raw {raw}; clock skew {skew:.1f} s"
    finally:
        if conn is None:
            c.close()


def check_opensearch():
    from tmc.os_client import make_client
    cfg = opensearch_settings()
    host = urlparse(cfg["url"]).hostname if "url" in cfg else _host(get("TMC_OS_URL", ""))
    try:
        cl = make_client(cfg)
        n = cl.count(index=cfg["index"])["count"]
        return (OK if n else CRIT), f"{host}: index {cfg['index']} reachable, {n:,} documents"
    except Exception as exc:                                        # noqa: BLE001
        return CRIT, f"cannot query OpenSearch at {host}: {type(exc).__name__}: {str(exc)[:120]}"


def check_model():
    from tmc import assets
    from tmc import remote
    if remote.is_remote():
        try:
            i = remote.info()
            assets.verify_checksums()
            return OK, f"hosted models: {i['model_version']} on the model server; head digests equal the manifest; encoder {i['encoder']['revision'][:8]}"
        except Exception as exc:                                    # noqa: BLE001
            return CRIT, f"model server: {type(exc).__name__}: {str(exc)[:140]}"
    try:
        assets.verify_checksums()
        heads = sorted((ROOT / "assets" / "heads").glob("*.safetensors"))
        cache = ROOT / "assets" / "hf_cache"
        if len(heads) != 5:
            return CRIT, f"expected 5 head files, found {len(heads)}"
        if not cache.is_dir() or not any(cache.iterdir()):
            return CRIT, "assets/hf_cache (bge-m3) is missing"
        return OK, "checksums verified; 5 seed heads; encoder cache present"
    except Exception as exc:                                        # noqa: BLE001
        return CRIT, f"model assets: {type(exc).__name__}: {str(exc)[:140]}"


def check_gpu():
    from tmc import gpu_guard
    g = gpu_state = gpu_guard.gpu_state()
    if not g:
        return WARN, "nvidia-smi unavailable: the encoder will run on CPU (slow)"
    free = g["free_mib"] / 1024
    need = gpu_guard.LIMITS["gpu_free_preflight_gib"]
    return (OK if free >= need else WARN), f"{free:.1f} GiB free of {g['total_mib'] / 1024:.0f} GiB (the guard needs {need:g} GiB; below that the job refuses to start)"


def check_disk():
    free = shutil.disk_usage(ROOT).free / 1e9
    for d in (acq.DATA_DIR, acq.STATE_DIR, acq.LOG_DIR, ROOT / "reports", ROOT / "populations"):
        try:
            d.mkdir(parents=True, exist_ok=True)
            probe = d / ".doctor_probe"
            probe.write_text("x")
            probe.unlink()
        except OSError as exc:
            return CRIT, f"{d} is not writable: {exc}"
    return (CRIT if free < health.T["disk_crit_gb"] else WARN if free < health.T["disk_warn_gb"] else OK), f"{free:.0f} GB free; data/state/logs/reports writable"


def check_locks():
    out = []
    for name in ("/tmp/tmc_cycle.lock", "/tmp/tmc_policy_eval.lock"):
        held = subprocess.run(["fuser", name], capture_output=True, text=True).stdout.split() if shutil.which("fuser") and os.path.exists(name) else []
        out.append(f"{os.path.basename(name)}: {'held by pid ' + ','.join(held) if held else 'free'}")
    st = supervisor.status()
    if st["pid"] and not st["running"]:
        out.append("stale supervisor pid file")
        return WARN, "; ".join(out)
    return OK, "; ".join(out)


def check_raw_freshness():
    conn = psycopg.connect(resolve_dsn(), connect_timeout=10, options="-c default_transaction_read_only=on", row_factory=psycopg.rows.dict_row)
    try:
        def q(sql, p=None):
            with conn.cursor() as cur:
                cur.execute(sql, p)
                return cur.fetchall()
        res = [c for c in health.checks(q, schema_name()) if c["name"] == "raw_feed"]
    finally:
        conn.close()
    return (res[0]["level"], res[0]["text"]) if res else (WARN, "no raw_feed result")


def check_masterlist():
    lag = masterlist.lag_minutes()
    if lag is None:
        return WARN, "no local master file list yet (the first `gtm acquire --refresh` fetches it)"
    return (OK if lag <= health.T["masterlist_warn_min"] else WARN), f"newest entry {masterlist.newest_ts()} ({lag:.0f} min behind)"


def check_mode():
    s, raw = schema_name(), acq.raw_schema()
    prod = guard.targets_production(s, raw)
    on = guard.production_enabled()
    old = [p for p in watchdog.list_procs() if any(m in p[2] for m in OLD_PIPELINE_MARKERS) and "doctor" not in p[2]]
    if on and prod and old:
        return CRIT, f"GTM_PRODUCTION=1 but the previous pipeline is still running ({len(old)} process(es), e.g. pid {old[0][0]}): stop it first (cutover runbook)"
    if prod and not on:
        return OK, f"rehearsal mode: targets are production (tmc={s}, raw={raw}) but GTM_PRODUCTION=0, so writes are refused; the previous pipeline is live ({len(old)} processes)"
    return OK, f"tmc={s} raw={raw} GTM_PRODUCTION={'1' if on else '0'}; previous pipeline processes: {len(old)}"


CHECKS = [("env", check_env), ("python", check_python), ("database", check_db), ("opensearch", check_opensearch), ("model", check_model),
          ("gpu", check_gpu), ("disk", check_disk), ("locks", check_locks), ("raw_feed", check_raw_freshness), ("masterlist", check_masterlist),
          ("mode", check_mode)]


def run_all(only=None):
    out = []
    for name, fn in CHECKS:
        if only and name not in only:
            continue
        try:
            lvl, text = fn()
        except Exception as exc:                                    # noqa: BLE001 (a failing check is a finding, not a crash)
            lvl, text = CRIT, f"check crashed: {type(exc).__name__}: {str(exc)[:140]}"
        out.append(dict(name=name, level=lvl, text=text))
    return out


def main(as_json=False):
    res = run_all()
    worst = max((r["level"] for r in res), key=lambda l: {OK: 0, WARN: 1, CRIT: 2}[l])
    if as_json:
        print(json.dumps(dict(level=worst, checks=res), indent=1))
    else:
        for r in res:
            print(f"[{r['level']:<4}] {r['name']:<11} {r['text']}")
        print(f"\ndoctor: {worst}")
    return {OK: 0, WARN: 1, CRIT: 2}[worst]
